"""The engine's one store (spec [ap:D0GOY0] §3): one SQLite file holding every engine module's tables.

What a caller learns:

- ``Store.open(path=None)``: the live file, ``$XDG_STATE_HOME/opencode-companion/engine/engine.sqlite3`` on the WSL
  disk (``OC_ENGINE_DIR`` names another folder, for tests and tools). Never under ``/mnt/``: working SQLite files and
  their locks stay on the WSL disk (``docs/session-history.md``); backups reach the Manager Library.
- ``Store.memory()``: the same store in memory, for tests.
- ``store.close()`` (or ``with Store.open() as store:``) closes the file; a store dropped without it closes as its last
  reference goes, so a one-line ``Seats.open().holder(…)`` leaves nothing open.
- ``store.schema(name, steps)``: bring one module's tables up to date, additively. ``name`` is the module
  (``seats``) or one part of it (``seats.tenures``); each name keeps its own version, so parts built side by side never
  share a counter. A step is one SQL statement or a sequence of them, applied once, in order, and never edited after
  it ships (append a step instead).
- ``with store.write(module) as tx:`` one transaction (``BEGIN IMMEDIATE``, so writers across processes queue
  behind the busy timeout). ``tx.execute(sql, args)`` may write only tables named with the module's prefix:
   ``engine_``, ``seats_``, ``meta_``, ``sb_`` (the Switchboard), ``desk_``. Anything else is refused with ``WriteRefused`` and the
  transaction rolls back. A write of the same module nests into the open transaction; another module's is refused.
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

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Iterator, Sequence
import weakref

MODULES = ("engine", "seats", "meta", "sb", "desk", "alloc")  # each writes only tables named "<module>_…"
STORE_DIR_ENV = "OC_ENGINE_DIR"
FILE_NAME = "engine.sqlite3"
BUSY_SECONDS = 30.0   # how long a writer waits for another process's transaction before giving up
LOCK_SECONDS = 2 * BUSY_SECONDS   # how long a thread waits for another thread's use of the store (one transaction that
                                  # waited the busy timeout to begin, then ran) before it is refused: never a hang

# The engine's own tables (module "engine"). The keeper (S-B) and the journal (S-C) append their steps here.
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
META_KINDS: tuple = ("seat.started", "seat.ended", "steer.arrived", "leg.changed", "conductor.seated", "conductor.gone",
                     "pause.changed", "session.closed", "session.captured", "session.forgotten", "session.context",
                     "hold.admitted", "hold.released", "hold.refused", "hold.orphaned")
# The Switchboard's verdicts and decisions: unit 1's turn-end verdicts (names and meanings unchanged; seat.failed, a
# turn that ended on an error its backend recorded, joined them: [ap:Q6S2S2]), a rule's timer, a commitment's change and
# an action's outcome.
SB_KINDS: tuple = ("socket.landed", "seat.halted", "seat.gone", "seat.failed", "seat.rested", "seat.stalled",
                   "seat.waiting", "timer.fired", "commitment.changed", "action.done")
ALLOC_KINDS: tuple = ("alloc.policy_changed", "alloc.look_recorded")
EVENT_KINDS: tuple = META_KINDS + SB_KINDS + ALLOC_KINDS
# kind → the module that may record it: one writer per kind (§7). steer.arrived is Meta's alone: the watches read it
# (§19), and never write it.
WRITERS: dict = {**{k: ("meta",) for k in META_KINDS}, **{k: ("sb",) for k in SB_KINDS},
                **{k: ("alloc",) for k in ALLOC_KINDS}}

_NAME = re.compile(r"^(?P<module>[a-z]+)(?:\.[a-z][a-z0-9_]*)?$")
_TRUSTED, _READ_ONLY = object(), object()
_READS = {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
_READ_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list",
                 "journal_mode", "synchronous", "busy_timeout", "foreign_keys", "user_version", "data_version",
                 "page_count", "page_size", "freelist_count", "integrity_check", "quick_check"}   # read, never set
# The six introspection pragmas always carry the table/index name in SQLite's arg2; they never write. Every other
# readable pragma above is a value-bearing one (journal_mode, busy_timeout, …) and stays argument-free here.
_INTROSPECTION_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list"}
# action → which callback arguments name what it writes (each must carry the module's prefix)
_WRITES = {
    sqlite3.SQLITE_INSERT: (0,), sqlite3.SQLITE_UPDATE: (0,), sqlite3.SQLITE_DELETE: (0,),
    sqlite3.SQLITE_CREATE_TABLE: (0,), sqlite3.SQLITE_CREATE_VIEW: (0,),
    sqlite3.SQLITE_CREATE_INDEX: (0, 1), sqlite3.SQLITE_CREATE_TRIGGER: (0, 1),
    sqlite3.SQLITE_REINDEX: (0,),   # SQLite asks it of every index a CREATE INDEX builds
    sqlite3.SQLITE_ALTER_TABLE: (1,),
}


class StoreError(Exception):
    """A store operation refused or failed, said plainly."""


class WriteRefused(StoreError):
    """A write outside the writing module's own tables, or any write through ``read``: nothing was written."""


class OnceRefused(StoreError):
    """A second act on a once-only key: it was already acted on, or another process holds its intent."""


class OnceCancelled(OnceRefused):
    """A caller's read-only guard refused inside BEGIN IMMEDIATE before any engine_once row was written."""


@dataclass(frozen=True)
class Pending:
    """An intent recorded with no outcome yet: its act may or may not have happened, so it is reconciled, never
    simply repeated."""
    key: str
    intent: dict
    intent_at: float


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


# @beacon[
#   id=engine@Store,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=The engine's one SQLite store including module desk: additive schemas and prefix-authorized BEGIN IMMEDIATE writes; read() never writes and read_snapshot() holds one read-only WAL generation including on Store.reader(). Nested snapshots join a write without ending it and exclude further writes or once-only records. once(key) commits intent before effect; Act.intend(guard) evaluates a read-only guard under the same writer lock and rolls back with OnceCancelled before inserting on refusal. Journal ownership and online backup remain unchanged; one re-entrant lock protects the connection across threads.,
# ]
class Store:
    """One engine store: one SQLite connection with the prefix rule, the schema versions and the once-only acts,
    shared by every thread of the process under the store's one lock (``_held``)."""

    def __init__(self, db: sqlite3.Connection, path: Path | None):
        self._lock = threading.RLock()   # the one lock: the connection and every piece of state below (``_held``)
        self.db = db
        self.path = path
        self.db.row_factory = sqlite3.Row
        self._mode: Any = _TRUSTED
        self._denied: str | None = None
        self._tx: Tx | None = None
        self._read_tx: ReadSnapshot | None = None
        self._versions: dict[str, int] = {}
        self.db.set_authorizer(_authorizer(weakref.ref(self)))   # weakly: a dropped store closes at once
        self._run("CREATE TABLE IF NOT EXISTS engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, "
                  "updated_at REAL NOT NULL)")
        self._mode = _READ_ONLY
        self.schema("engine", ENGINE_SCHEMA)

    # ------------------------------------------------------------------ opening

    @classmethod
    def open(cls, path: str | os.PathLike | None = None) -> "Store":
        """The file store: WAL, ``synchronous=FULL`` and a busy timeout, in a private folder on the WSL disk."""
        path = Path(path) if path else default_path()
        resolved = path.expanduser().resolve()
        if resolved.as_posix().startswith("/mnt/"):
            raise StoreError(f"the engine's store stays on the WSL disk, never under /mnt/ ({resolved}): SQLite's "
                             "locks are unreliable on the Windows drive; its backups reach the Manager Library")
        resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(resolved.parent, 0o700)
        db = sqlite3.connect(resolved, isolation_level=None, timeout=BUSY_SECONDS, cached_statements=0,
                             check_same_thread=False)   # any thread, one at a time: the store's lock (_held)
        try:
            db.execute(f"PRAGMA busy_timeout={int(BUSY_SECONDS * 1000)}")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            os.chmod(resolved, 0o600)
            return cls(db, resolved)
        except BaseException:
            db.close()
            raise

    @classmethod
    def reader(cls, path: str | os.PathLike | None = None) -> "Store":
        """A read-only view of a store file (``oc.sh meta``, ``meta compare``): SQLite's ``mode=ro``, every statement
        under the read rule, no schema step. ``read_snapshot()`` opens a read-only BEGIN DEFERRED WAL snapshot too.
        A module's ``schema()`` is a no-op when the file already holds that version, and refused otherwise;
        any write is refused. A missing file raises."""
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
        store._read_tx = None
        store._versions = {r["name"]: r["version"] for r in db.execute("SELECT name, version FROM engine_schema")}
        db.set_authorizer(_authorizer(weakref.ref(store)))
        store.read_only = True
        return store

    @classmethod
    def memory(cls) -> "Store":
        """The in-memory adapter: the same interface and rules, nothing on disk (tests)."""
        return cls(sqlite3.connect(":memory:", isolation_level=None, cached_statements=0, check_same_thread=False),
                   None)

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

    def schema(self, name: str, steps: Sequence) -> int:
        """Bring ``name``'s tables to version ``len(steps)``: apply the steps not yet applied, in order, in one
        transaction, under the module's prefix rule. → the version. Additive: a store a newer build migrated further
        is left as it is (its extra tables and columns do not disturb older code)."""
        module = _module_of(name)
        wanted = len(steps)
        with self._held():
            if self._versions.get(name, -1) >= wanted:
                return self._versions[name]
            with self.write(module) as tx:
                row = self._run("SELECT version FROM engine_schema WHERE name=?", (name,)).fetchone()
                version = row[0] if row else 0
                for step in steps[version:]:
                    for statement in ([step] if isinstance(step, str) else step):
                        tx.execute(statement)
                if version < wanted:
                    self._run("INSERT INTO engine_schema(name, version, updated_at) VALUES (?,?,?) ON CONFLICT(name) "
                              "DO UPDATE SET version=excluded.version, updated_at=excluded.updated_at",
                              (name, wanted, time.time()))
            self._versions[name] = max(version, wanted)
            return self._versions[name]

    # ------------------------------------------------------------------ write and read

    @contextmanager
    def write(self, module: str) -> Iterator["Tx"]:
        """One transaction for ``module``; it commits when the block ends and rolls back on any exception. The store's
        lock is held from ``BEGIN`` to ``COMMIT``: another thread's statement never joins this transaction, and another
        thread's write waits for it (as another process's does) instead of nesting into it or being refused."""
        if module not in MODULES:
            raise StoreError(f"{module!r} is not an engine module ({', '.join(MODULES)})")
        if getattr(self, "read_only", False):
            raise WriteRefused(f"a {module} write on a read-only store (Store.reader): nothing was written")
        with self._held():
            if self._read_tx is not None:
                raise StoreError(f"a {module} write inside an open read_snapshot()")
            if self._tx is not None:   # this thread's own open transaction: no other thread holds the lock now
                if self._tx.module != module:
                    raise StoreError(f"a {module} write inside the open {self._tx.module} transaction: one module's "
                                     "transaction at a time")
                yield self._tx   # the same module nests into the open transaction
                return
            self._run("BEGIN IMMEDIATE")
            tx = self._tx = Tx(self, module)
            try:
                yield tx
            except BaseException:
                self._tx = None
                self._rollback()
                raise
            self._tx = None
            try:
                self._run("COMMIT")
            except BaseException:
                self._rollback()
                raise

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
        """Every intent with no outcome, oldest first: an act that may or may not have happened."""
        with self._held():
            rows = self._run("SELECT key, intent, intent_at FROM engine_once WHERE outcome IS NULL "
                             "ORDER BY intent_at, key").fetchall()
        return [Pending(r["key"], json.loads(r["intent"]), r["intent_at"]) for r in rows]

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
            return self._deny(f"PRAGMA {arg1} belongs to the store")
        if mode is _READ_ONLY:
            return self._deny("a read never writes")
        names = _WRITES.get(action)
        if names is None:
            return self._deny("only inserts, updates, deletes and additive DDL on the module's own tables")
        if db_name not in (None, "main"):
            return self._deny(f"the store has one database (not {db_name})")
        args = (arg1, arg2)
        for i in names:
            name = args[i] or ""
            if name.startswith("sqlite_"):
                continue   # SQLite's own names (sqlite_master, sqlite_sequence, autoindexes); no user object has one
            if not name.startswith(mode):
                return self._deny(f"module {mode[:-1]!r} may write only {mode}* tables, not {name}")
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


class Tx:
    """One module's open transaction: ``execute``/``executemany`` under the module's prefix rule. It belongs to the
    thread that opened it (which holds the store's lock until it ends); used from another thread, it waits for that
    end and is then refused as ended."""

    def __init__(self, store: Store, module: str):
        self.store = store
        self.module = module
        self.prefix = module + "_"

    def execute(self, sql: str, args: Sequence = ()) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(self.prefix, sql, args, f"{self.module} write refused")

    def executemany(self, sql: str, rows: Sequence[Sequence]) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(self.prefix, sql, rows, f"{self.module} write refused", many=True)

    def event(self, kind: str, *, at: float | None = None, program: str | None = None, session: str | None = None,
              subject: str | None = None, **fields) -> int:
        """Append one journal event inside this transaction, recorded as this module's (§21). The store writes the
        row, never the module's SQL, so the prefix rule stays exceptionless. ``kind``: one of EVENT_KINDS. → its id."""
        with self.store._held():
            self._open()
            if kind not in EVENT_KINDS:
                raise StoreError(f"{kind!r} is not an event kind (the closed list: {', '.join(EVENT_KINDS)})")
            if self.module not in WRITERS[kind]:
                raise WriteRefused(f"{kind} is recorded by {' or '.join(WRITERS[kind])}, never by {self.module} "
                                   "(one writer per kind)")
            cursor = self.store._run(
                "INSERT INTO engine_events(at, kind, module, program, session, subject, body) VALUES (?,?,?,?,?,?,?)",
                (time.time() if at is None else float(at), kind, self.module, program, session, subject, _dump(fields)))
            return int(cursor.lastrowid)

    def _open(self) -> None:
        if self.store._tx is not self:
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

    def intend(self, intent: dict, *, guard: Callable[[ReadSnapshot], bool] | None = None) -> dict:
        """Commit intent before effect; a falsy read-only guard inside BEGIN IMMEDIATE cancels with zero rows."""
        if self.outcome is not None:
            raise OnceRefused(f"{self.key} was already acted on ({self.outcome}); it is never acted on again")
        if self.intent is not None:
            raise OnceRefused(f"{self.key} already holds an intent: reconcile it, never replace it")
        text, at = _dump(intent), time.time()
        try:
            with self.store._own():
                if guard is not None:
                    snap = self.store._read_tx = ReadSnapshot(self.store)
                    try:
                        allowed = bool(guard(snap))
                    finally:
                        snap._closed = True
                        self.store._read_tx = None
                    if not allowed:
                        raise OnceCancelled(f"{self.key}: caller guard refused before intent")
                self.store._run("INSERT INTO engine_once(key, intent, intent_at) VALUES (?,?,?)", (self.key, text, at))
        except sqlite3.IntegrityError:
            self._load(self.store._once_row(self.key))
            raise OnceRefused(f"{self.key}: another process recorded its intent first") from None
        self.intent, self.intent_at = json.loads(text), at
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
