"""The engine's one store (Destination 2, I-1): one SQLite file holding every engine module's tables.

What a caller learns:

- ``Store.open(path=None, *, create=False, exclusive=False)``: enforces F1's three live-store refusals (``/mnt/``, test process,
  unadmitted checkout) BEFORE any ``mkdir``, maintenance-lock open, ``sqlite3.connect``, pragmas, or schema step;
  takes a shared non-blocking ``flock`` on ``maintenance_lock_path(path)`` (refusing ``store_maintenance`` while
  exclusively locked), or an exclusive hold (refusing ``store_in_use`` while any holder exists);
  refuses ``store_missing`` when absent unless ``create=True``; sets
  ``auto_vacuum=INCREMENTAL`` on brand-new stores and WAL/FULL/busy_timeout/foreign_keys with a 64 MiB
  ``journal_size_limit`` at log reset (SQLite owns automatic PASSIVE checkpoints); validates every existing
  ``engine_schema`` row against the static literal ``SCHEMA_CODE_VERSIONS`` table and writer floors before running
  ``ENGINE_SCHEMA`` (steps 1-9 empty, breaking step 10 dropping ``engine_once``, ``engine_heartbeat``,
  ``engine_events``, ``engine_restore_receipts``, empty breaking step 11 raising ``engine``'s writer floor to 11
  while keeping reader floor at 10); reads no restore marker.
- ``Store.memory()``: the same store in memory, for tests.
- ``Store.reader(path, raise_on_stale=False)`` / ``store.check_reader_floors()``: takes the same shared
  non-blocking maintenance ``flock`` (refusing ``store_maintenance`` or ``store_missing``), validates EVERY
  ``engine_schema`` row against ``SCHEMA_CODE_VERSIONS`` (unconditional ``StoreError``, closing ``db`` and
  releasing the lock in ``Store.reader``) and then checks positive ``min_reader_version`` floors
  (``StaleBuildError``).
- ``with store.write(module) as tx:`` takes ONLY one module name in ``MODULES`` or one exact canonical sorted tuple
  in ``ALLOWED_MODULE_COMPOSITIONS`` (17 static compositions; ``ALLOWED_MODULE_PAIRS`` is its five 2-element tuples;
  ``warm`` stays single-module; ``desk`` combines with ``state`` or the bound close-filler modules). Argument validation precedes
  ``BEGIN IMMEDIATE``; writer-floor and static schema-membership checks run INSIDE the outermost ``BEGIN IMMEDIATE``
  (B2), rolling back with zero bytes written on refusal. Exact-table ownership applies to ``state``, ``warm``,
  ``seats``, ``purge``, ``supervision``, ``operations``, ``dev_roots``, ``snapshots``, ``login``, and ``neon_gate``; ``<module>_`` prefix ownership applies to ``engine``, ``app``, ``optimizer``, ``refusals``, ``proxy``,
  ``desk``, ``alloc``, ``mark``, ``prog``, ``relay``. Reads stay open inside any write transaction. Outermost
  file-backed ``"state"`` commits touch 0-byte ``state.wake`` post-COMMIT (raising ``StateWakeSignalError`` on
  ``OSError`` while leaving the committed row intact).
- ``store.schema(name, steps, min_writer_version=0, min_reader_version=0)``: requires ``name`` to be a ``"kept"``
  entry in ``SCHEMA_CODE_VERSIONS``. A ``RebuildTable(table, create_sql, index_sql)`` step redefines an owned
  table inside that same schema transaction, with foreign keys off only under ``_held`` and restored afterwards.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import fcntl
import os
from pathlib import Path
import pwd
import re
import sqlite3
import sys
import threading
import time
from typing import Any, Callable, Iterator, Sequence
import weakref

MODULES: tuple[str, ...] = (
    "engine",
    "state",
    "seats",
    "desk",
    "alloc",
    "mark",
    "prog",
    "relay",
    "warm",
    "optimizer",
    "purge",
    "supervision",
    "operations",
    "dev_roots",
    "snapshots",
    "login",
    "app",
    "refusals",
    "neon_gate",
    "proxy",
)
ALLOWED_MODULE_COMPOSITIONS: frozenset[tuple[str, ...]] = frozenset({
    # 2-tuples (5 — exact ALLOWED_MODULE_PAIRS; warm stays single-module)
    ("alloc", "state"),
    ("desk", "state"),
    ("operations", "state"),
    ("purge", "state"),
    ("state", "supervision"),
    # 3-tuples (7 — feature subsets with state, including the Desk close composition)
    ("alloc", "operations", "state"),
    ("alloc", "purge", "state"),
    ("alloc", "state", "supervision"),
    ("desk", "state", "supervision"),
    ("operations", "purge", "state"),
    ("operations", "state", "supervision"),
    ("purge", "state", "supervision"),
    # 4-tuples (4)
    ("alloc", "operations", "purge", "state"),
    ("alloc", "operations", "state", "supervision"),
    ("alloc", "purge", "state", "supervision"),
    ("operations", "purge", "state", "supervision"),
    # 5-tuple (1)
    ("alloc", "operations", "purge", "state", "supervision"),
})
ALLOWED_MODULE_PAIRS: frozenset[tuple[str, str]] = frozenset({
    ("alloc", "state"),
    ("desk", "state"),
    ("operations", "state"),
    ("purge", "state"),
    ("state", "supervision"),
})
_EXACT_MODULE_TABLES: dict[str, frozenset[str]] = {
    "state": frozenset({"programs", "sessions", "messages", "cutover"}),
    "warm": frozenset({"warm_bases"}),
    "seats": frozenset({"seats_fork_reports", "seats_fork_programs"}),
    "purge": frozenset({"purges", "purge_uses", "history_captures"}),
    "supervision": frozenset({"session_supervision", "recovered_generations", "unit_notices"}),
    "operations": frozenset({
        "opencode_restart_requests",
        "opencode_restart_runs",
        "standing_stand_downs",
        "program_waits",
        "delete_guard_mode",
        "backup_deadlines",
        "archive_targets",
        "program_archives",
        "halt_recovery_sessions",
        "lifecycle_dispositions",
        "flood_holds",
    }),
    "dev_roots": frozenset({"dev_roots"}),
    "snapshots": frozenset({"snapshots"}),
    "login": frozenset({"login_selection", "login_signins", "login_watch_registry", "login_watch_health"}),
    "neon_gate": frozenset({"neon_gate"}),
}

# @beacon[
#   id=engine-store@SCHEMA_CODE_VERSIONS,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=One literal schema code-version table, including state 17 for the additive explicit_closed carrier with floors 17/17 and operations 3 (flood_holds, floors 1/1). Preserve kept/retired membership and reject unlisted schemas or exceeded writer/reader floors at Store.open, transactions and Room reads without lazy imports or guessed versions.,
# ]
SCHEMA_CODE_VERSIONS: dict[str, tuple[int, str]] = {
    # Kept schemas (23 literal entries; unbuilt feature schemas land with their owning units)
    "engine": (11, "kept"),
    "state": (17, "kept"),
    "seats.forks": (1, "kept"),
    "desk": (4, "kept"),
    "alloc": (4, "kept"),
    "mark": (2, "kept"),
    "prog.records": (3, "kept"),
    "prog.boom": (4, "kept"),
    "prog.cards": (2, "kept"),
    "prog.reports": (1, "kept"),
    "relay": (2, "kept"),
    "warm": (2, "kept"),
    "optimizer": (1, "kept"),
    "supervision": (1, "kept"),
    "purge": (1, "kept"),
    "dev_roots": (1, "kept"),
    "snapshots": (1, "kept"),
    "login": (1, "kept"),
    "app": (1, "kept"),
    "refusals": (1, "kept"),
    "operations": (3, "kept"),
    "neon_gate": (1, "kept"),
    "proxy": (1, "kept"),
    # Retired schemas admitted at pin versions until cutover step 7c (23 literal entries; includes w4e fixtures)
    "seats.tenures": (3, "retired"),
    "seats.duties": (1, "retired"),
    "seats.coverage": (1, "retired"),
    "seats.recoveries": (2, "retired"),
    "seats.mirror": (2, "retired"),
    "seats.waits": (1, "retired"),
    "seats.queue": (5, "retired"),
    "meta.index": (12, "retired"),
    "meta.closes": (1, "retired"),
    "meta.records": (3, "retired"),
    "sb.cursor": (2, "retired"),
    "sb.switch": (2, "retired"),
    "sb.actions": (2, "retired"),
    "sb.commitments": (2, "retired"),
    "sb.mirror": (1, "retired"),
    "sb.watches": (4, "retired"),
    "msg": (3, "retired"),
    "strand": (1, "retired"),
    "dk": (1, "retired"),
    "prog.bookkeeping": (1, "retired"),
    "prog.rows": (1, "retired"),
    "desk.w4e_fixture": (1, "retired"),
    "mark.w4e_fixture": (1, "retired"),
}

STORE_DIR_ENV = "OC_ENGINE_DIR"
FILE_NAME = "engine.sqlite3"
BUSY_SECONDS = 30.0
WAL_LIMIT = 64 * 1024 * 1024
LOCK_SECONDS = 2 * BUSY_SECONDS

# Kept retirement allowlists and passive module-load constants until later units retire them.
RETIRED_TABLES: frozenset[str] = frozenset({"desk_deliveries", "seats_deliveries", "sb_digest"})
RETIRED_SCHEMA_NAMES: frozenset[str] = frozenset({"seats.deliveries", "sb.digest"})
RETENTION_DELETE_LIMIT = 500
RETENTION_EXAMINE_LIMIT = 2000
PROG_KINDS: tuple[str, ...] = (
    "prog.record_changed", "prog.wait_changed", "prog.sealed", "prog.reopened",
    "prog.seal_request_changed", "prog.pause_changed", "prog.config_changed",
    "prog.card_changed", "prog.owed_changed", "prog.report_changed", "prog.row_changed",
)
SEATS_KINDS: tuple[str, ...] = ("tenure.changed", "fork.reported")

# Private helper for idempotent pre-v9 floor column addition during Store.__init__.
_FLOOR_STEPS: tuple[tuple[str, str], ...] = (
    ("min_writer_version", "ALTER TABLE engine_schema ADD COLUMN min_writer_version INTEGER NOT NULL DEFAULT 0"),
    ("min_reader_version", "ALTER TABLE engine_schema ADD COLUMN min_reader_version INTEGER NOT NULL DEFAULT 0"),
)

# Step numbers 1-9 kept empty so step numbers never collapse and no legacy backfill runs;
# step 10 drops the 4 cut engine tables and raises engine's writer/reader floors to 10;
# step 11 (empty breaking step) raises engine's writer floor to 11 (fencing engine<=10 writers for X16/X17).
ENGINE_SCHEMA: tuple[tuple[str, ...], ...] = (
    (),  # 1 (emptied)
    (),  # 2 (emptied)
    (),  # 3 (emptied)
    (),  # 4 (emptied)
    (),  # 5 (emptied)
    (),  # 6 (emptied)
    (),  # 7 (emptied)
    (),  # 8 (emptied)
    (),  # 9 (emptied)
    # 10 · Destination 2 breaking step: drop cut engine tables and fence older builds at floor 10
    (
        "DROP TABLE IF EXISTS engine_once",
        "DROP TABLE IF EXISTS engine_heartbeat",
        "DROP TABLE IF EXISTS engine_events",
        "DROP TABLE IF EXISTS engine_restore_receipts",
    ),
    # 11 · CH-A/CH-P breaking writer floor: fences engine<=10 on every Store.write across all modules
    (),
)

_NAME = re.compile(r"^(?P<module>[a-z][a-z_]*)(?:\.[a-z][a-z0-9_]*)?$")
_TRUSTED, _READ_ONLY = object(), object()
_READS = {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
_READ_PRAGMAS = {
    "table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list",
    "journal_mode", "synchronous", "busy_timeout", "foreign_keys", "auto_vacuum", "user_version", "data_version",
    "page_count", "page_size", "freelist_count", "integrity_check", "quick_check",
}
_INTROSPECTION_PRAGMAS = {
    "table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list",
}
_TABLE_ONLY_ACTIONS = {
    sqlite3.SQLITE_INSERT: 0,
    sqlite3.SQLITE_UPDATE: 0,
    sqlite3.SQLITE_DELETE: 0,
    sqlite3.SQLITE_CREATE_TABLE: 0,
    sqlite3.SQLITE_CREATE_VIEW: 0,
    sqlite3.SQLITE_ALTER_TABLE: 1,
}
_SCHEMA_TABLE_ONLY_ACTIONS = {
    sqlite3.SQLITE_DROP_TABLE: 0,
}
_OBJECT_TABLE_ACTIONS = {
    sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_CREATE_TRIGGER,
    sqlite3.SQLITE_DROP_TRIGGER,
}
_SCHEMA_OBJECT_TABLE_ACTIONS = {
    sqlite3.SQLITE_DROP_INDEX,
}


class StoreError(Exception):
    """A store operation refused or failed, said plainly."""


class StateWakeSignalError(StoreError):
    """Committed SQLite state row stands, but touching post-COMMIT state.wake failed; callers never resend."""


class WriteRefused(StoreError):
    """A write outside the writing module's own tables, or any write through ``read``: nothing was written."""


# @beacon[
#   id=engine-store@RebuildTable,
#   slice_labels=opc-engine,opc-data-map,opc-stores,
#   kind=ast,
#   comment=One Store-owned table redefinition step for Store.schema: the caller gives the table, its full new CREATE naming the table, and its index statements. Store copies through a transient table with foreign keys off for that transaction, under the module's authorizer rule, and proves the same columns, rows, inventory, foreign keys and integrity before commit.,
# ]
@dataclass(frozen=True)
class RebuildTable:
    """One schema step: redefine an owned table from verbatim DDL, preserving columns, rows and indexes."""

    table: str
    create_sql: str
    index_sql: tuple[str, ...]


# @beacon[
#   id=engine-store@StaleBuildError,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=One breaking-epoch refusal at the Store authority: names the schema, the store's floor and this build's literal code version from SCHEMA_CODE_VERSIONS, says nothing was written and names the cure (restart on published origin/main). Raised by Store.open, Store.schema, Store.write inside its outermost BEGIN IMMEDIATE, and Store.check_reader_floors.,
# ]
class StaleBuildError(WriteRefused):
    """This process's build is older than a breaking epoch the store records: nothing was written."""

    def __init__(self, schema_name: str, disk_floor: int, code_version: int, *, floor_kind: str = "writer"):
        self.schema_name = schema_name
        self.disk_floor = int(disk_floor)
        self.code_version = int(code_version)
        self.floor_kind = floor_kind
        super().__init__(
            f"stale build: {schema_name} needs {floor_kind} version >= {self.disk_floor}, this build carries "
            f"{self.code_version}: restart this process on published origin/main (nothing was written)"
        )


class ProgError(StoreError):
    """The base of every ``engine.prog`` error: the program records' domain failure, said plainly."""


class ProgNotMigrated(ProgError):
    """The program records are not migrated yet: every writer and replacement reader refuses with zero side effects."""


class ProgNotFound(ProgError, LookupError):
    """A program record that does not exist."""


class ProgConflict(ProgError):
    """A compare-and-set version mismatch or an illegal transition: the enclosing transaction rolls back."""


class ProgInvalidRecord(ProgError, ValueError):
    """A malformed handle, kind, subkind, ending or JSON payload."""


@dataclass(frozen=True)
class RetentionStep:
    """Outcome of one bounded retention step inside a single ``BEGIN IMMEDIATE`` transaction."""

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
    ``BEGIN IMMEDIATE`` transaction."""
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
            chunk = to_delete[at : at + 500]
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


# @beacon[
#   id=engine-store@maintenance_lock_path,
#   slice_labels=opc-engine,opc-data-map,opc-stores,
#   kind=ast,
#   comment=Returns the canonical U8-P9 maintenance lock path '<resolved_store>.maintenance.lock' shared by Store.open/Store.reader (LOCK_SH|LOCK_NB), Store.open(exclusive=True) and backup restore_in_place (LOCK_EX|LOCK_NB).,
# ]
def maintenance_lock_path(path: str | os.PathLike[str]) -> Path:
    """Canonical maintenance lock path ``<resolved_store>.maintenance.lock`` (U8-P9, 15-s15:115)."""
    resolved = Path(path).expanduser().resolve()
    return Path(f"{resolved}.maintenance.lock")


def _acquire_maintenance_lock(resolved: Path, *, create: bool, exclusive: bool = False) -> int:
    """Take the non-blocking shared or exclusive maintenance ``flock`` for a store connection's life.

    Shared opens refuse ``store_maintenance`` under an exclusive holder; exclusive opens refuse ``store_in_use``
    under any holder. Missing paths outside ``create=True`` refuse without creating directories or lockfiles.
    """
    lock_path = maintenance_lock_path(resolved)
    lock_mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    refusal = "store_in_use" if exclusive else "store_maintenance"
    if not create:
        if not resolved.parent.exists():
            raise StoreError(f"store_missing: no engine store at {resolved}")
        if not resolved.exists():
            if lock_path.exists():
                try:
                    probe_fd = os.open(lock_path, os.O_RDONLY | os.O_CLOEXEC)
                except FileNotFoundError:
                    raise StoreError(f"store_missing: no engine store at {resolved}") from None
                try:
                    try:
                        fcntl.flock(probe_fd, lock_mode | fcntl.LOCK_NB)
                    except OSError as err:
                        if isinstance(err, BlockingIOError) or err.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                            raise StoreError(f"{refusal}: {resolved} is locked for maintenance") from None
                        raise
                finally:
                    os.close(probe_fd)
            raise StoreError(f"store_missing: no engine store at {resolved}")
    else:
        resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(resolved.parent, 0o700)

    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, lock_mode | fcntl.LOCK_NB)
        except OSError as err:
            if isinstance(err, BlockingIOError) or err.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise StoreError(f"{refusal}: {resolved} is locked for maintenance") from None
            raise
        if not create and not resolved.exists():
            raise StoreError(f"store_missing: no engine store at {resolved}")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def patience(seconds: float) -> Iterator[None]:
    """Within the block, every ``Store.open()`` in this process waits at most ``seconds`` for another process."""
    global BUSY_SECONDS
    before, BUSY_SECONDS = BUSY_SECONDS, float(seconds)
    try:
        yield
    finally:
        BUSY_SECONDS = before


def _authorizer(store: weakref.ref):
    """The connection's authorizer, reached through a weak reference so a dropped store closes immediately."""
    def authorize(action, arg1, arg2, db_name, source):
        owner = store()
        return sqlite3.SQLITE_DENY if owner is None else owner._authorize(action, arg1, arg2, db_name, source)
    return authorize


def _module_of(name: str) -> str:
    m = _NAME.match(name or "")
    if not m or m["module"] not in MODULES:
        raise StoreError(f"{name!r} is not an engine module (one of {', '.join(MODULES)}, optionally `.part`)")
    return m["module"]


def _static_code_version(name: str) -> int:
    """Return this build's literal code version for ``name``, raising StoreError for any unlisted name."""
    entry = SCHEMA_CODE_VERSIONS.get(name)
    if entry is None:
        raise StoreError(f"unknown schema name in engine_schema: {name!r}")
    return entry[0]


def _validate_write_module(module: Any) -> tuple[str, ...]:
    """Accept ONLY a single module name in MODULES or an exact sorted tuple in ALLOWED_MODULE_COMPOSITIONS."""
    if isinstance(module, str):
        if module not in MODULES:
            raise StoreError(f"unsupported write module {module!r}: must be one of {', '.join(MODULES)}")
        return (module,)
    if type(module) is tuple and module in ALLOWED_MODULE_COMPOSITIONS:
        return module
    raise StoreError(
        f"unsupported write module or composition {module!r}: allowed single modules {MODULES} "
        f"or compositions {sorted(ALLOWED_MODULE_COMPOSITIONS)}"
    )


def _canonical_live_path() -> Path:
    """The operating-system account's live store, independent of HOME and XDG overrides."""
    return (
        Path(pwd.getpwuid(os.getuid()).pw_dir)
        / ".local"
        / "state"
        / "opencode-companion"
        / "engine"
        / FILE_NAME
    ).resolve()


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
        return not (
            manifest
            and manifest["mode"] == MODE_CHECKOUT_LOCAL
            and Path(manifest["checkout"]).resolve() == repo_root
        )
    except (OSError, ValueError, SourceError):
        return True


# @beacon[
#   id=engine@Store,
#   slice_labels=opc-engine,opc-data-map,opc-stores,
#   kind=ast,
#   comment=One SQLite store across 20 MODULES with exact-table and prefix authorization, static ALLOWED_MODULE_COMPOSITIONS, C7 cutover_write, F1 live-store refusals, shared or exclusive non-blocking maintenance flock and explicit create. Store.open keeps one 30 s busy bound and WAL/FULL/foreign_keys, adds journal_size_limit=WAL_LIMIT (64 MiB at log reset), and leaves automatic PASSIVE checkpoints to SQLite. Preserve brand-new incremental vacuum, literal schema floors, post-COMMIT state.wake and writer-floor checks inside BEGIN IMMEDIATE.,
# ]
class Store:
    """One engine store: one SQLite connection enforcing I-1's module/pair authority, static literal schema floors,
    F1 live-store open guards, and U8-P9 shared or exclusive maintenance flock, shared across threads under ``_held``.
    File writers keep the 30 s busy bound and a 64 MiB WAL reset limit with SQLite-owned checkpoints."""

    def __init__(self, db: sqlite3.Connection, path: Path | None, *, _maint_lock_fd: int | None = None):
        self._lock = threading.RLock()
        self.db = db
        self.path = path
        self._maint_lock_fd: int | None = None
        self.db.row_factory = sqlite3.Row
        self._mode: Any = _TRUSTED
        self._denied: str | None = None
        self._tx: Tx | None = None
        self._read_tx: ReadSnapshot | None = None
        self._versions: dict[str, int] = {}
        self._min_writers: dict[str, int] = {}
        self._min_readers: dict[str, int] = {}
        self._has_floor_columns: bool = False
        self.reader_stale_error: StaleBuildError | None = None
        self._in_schema: bool = False
        self._stmt_created_indexes: set[str] = set()
        self._reindex_index_tables: dict[str, str] = {}
        self.db.set_authorizer(_authorizer(weakref.ref(self)))
        self._run(
            "CREATE TABLE IF NOT EXISTS engine_schema("
            "name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL, "
            "min_writer_version INTEGER NOT NULL DEFAULT 0, "
            "min_reader_version INTEGER NOT NULL DEFAULT 0)"
        )
        # Hydrate first without mutating a pre-v9 DB, then validate EVERY existing schema row and positive
        # writer floor BEFORE adding floor columns or running ENGINE_SCHEMA step 10 (P1.3.R3).
        self._hydrate_schema_table()
        for name in self._versions:
            _static_code_version(name)
        for name, floor in self._min_writers.items():
            if floor > 0:
                code_version = _static_code_version(name)
                if floor > code_version:
                    raise StaleBuildError(name, floor, code_version)
        if not self._has_floor_columns:
            existing_cols = {row["name"] for row in self._run("PRAGMA table_info(engine_schema)")}
            for col_name, alter_sql in _FLOOR_STEPS:
                if col_name not in existing_cols:
                    self._run(alter_sql)
            self._hydrate_schema_table()
        self._mode = _READ_ONLY
        self.schema("engine", ENGINE_SCHEMA, min_writer_version=11, min_reader_version=10)
        # Adopt ownership of the maintenance flock ONLY after __init__ cannot raise,
        # preventing __del__ double-close on failed opens.
        self._maint_lock_fd = _maint_lock_fd

    # ------------------------------------------------------------------ opening

    @classmethod
    def open(
        cls, path: str | os.PathLike | None = None, *, create: bool = False, exclusive: bool = False,
    ) -> "Store":
        """Open a private WSL writer; F1 refuses /mnt/, live store in tests, and live store from unadmitted checkouts
        BEFORE any mkdir, maintenance-lock open, sqlite3.connect, pragmas, or ENGINE_SCHEMA step.

        U8-P9: holds the shared maintenance flock (``store_maintenance`` under an exclusive holder), or with
        ``exclusive=True`` the exclusive flock (``store_in_use`` under any holder), until close. Missing stores
        refuse ``store_missing`` unless ``create=True``.
        Keeps SQLite's automatic PASSIVE checkpoint and bounds the reused WAL to ``WAL_LIMIT`` at log reset.
        """
        path = Path(path) if path else default_path()
        resolved = path.expanduser().resolve()
        if resolved.as_posix().startswith("/mnt/"):
            raise StoreError(
                f"the engine's store stays on the WSL disk, never under /mnt/ ({resolved}): SQLite's "
                "locks are unreliable on the Windows drive; its backups reach the Manager Library"
            )
        if resolved == _canonical_live_path():
            if (
                os.environ.get("OC_TEST_ISOLATION") == "1"
                or os.environ.get("PYTEST_CURRENT_TEST")
                or "pytest" in sys.modules
            ):
                raise StoreError(f"live_store_refused_in_test: pass an explicit private engine path ({resolved})")
            if _is_unadmitted_git_checkout():
                raise StoreError(f"live_store_refused_from_checkout: use a private engine path ({resolved})")
        if not isinstance(create, bool):
            raise ValueError(f"create must be a bool, got {create!r}")
        maint_fd = _acquire_maintenance_lock(resolved, create=create, exclusive=exclusive)
        db: sqlite3.Connection | None = None
        try:
            is_brand_new = create and (not resolved.exists() or resolved.stat().st_size == 0)
            if create:
                db = sqlite3.connect(
                    resolved,
                    isolation_level=None,
                    timeout=BUSY_SECONDS,
                    cached_statements=0,
                    check_same_thread=False,
                )
            else:
                db = sqlite3.connect(
                    f"{resolved.as_uri()}?mode=rw",
                    uri=True,
                    isolation_level=None,
                    timeout=BUSY_SECONDS,
                    cached_statements=0,
                    check_same_thread=False,
                )
            db.execute(f"PRAGMA busy_timeout={int(BUSY_SECONDS * 1000)}")
            if is_brand_new:
                db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute(f"PRAGMA journal_size_limit={WAL_LIMIT}")
            db.execute("PRAGMA foreign_keys=ON")
            os.chmod(resolved, 0o600)
            return cls(db, resolved, _maint_lock_fd=maint_fd)
        except BaseException:
            if db is not None:
                try:
                    db.close()
                except Exception:  # noqa: BLE001 — preserve original open failure
                    pass
            os.close(maint_fd)
            raise

    # @beacon[
    #   id=engine-store@Store.reader,
    #   slice_labels=opc-data-map,opc-room-api,opc-host-callers,
    #   kind=ast,
    #   comment=Open the existing read-only Store with an optional SQLite connection factory, preserving maintenance flock, busy bound, authorizer, floors and cleanup. The default remains sqlite3.Connection; App callers choose their existing per-operation serialization without a global factory switch.,
    # ]
    @classmethod
    def reader(
        cls, path: str | os.PathLike | None = None, *, raise_on_stale: bool = False,
        factory: type[sqlite3.Connection] = sqlite3.Connection,
    ) -> "Store":
        """Read-only view (SQLite mode=ro) holding a shared non-blocking maintenance flock (U8-P9).

        The optional factory changes only connection construction, not reader policy.
        Validates every engine_schema row via check_reader_floors: StaleBuildError closes db and releases
        the lock only when raise_on_stale=True; StoreError (unlisted schema) or any other exception closes
        db, releases the lock, and propagates unconditionally.
        """
        path = Path(path) if path else default_path()
        resolved = path.expanduser().resolve()
        maint_fd = _acquire_maintenance_lock(resolved, create=False)
        db: sqlite3.Connection | None = None
        try:
            db = sqlite3.connect(
                f"{resolved.as_uri()}?mode=ro",
                uri=True,
                isolation_level=None,
                timeout=BUSY_SECONDS,
                cached_statements=0,
                check_same_thread=False,
                factory=factory,
            )
            store = cls.__new__(cls)
            store._lock = threading.RLock()
            store.db, store.path = db, resolved
            store._maint_lock_fd = None
            db.row_factory = sqlite3.Row
            store._mode, store._denied, store._tx = _READ_ONLY, None, None
            store._read_tx = None
            store._in_schema = False
            store._stmt_created_indexes = set()
            store._reindex_index_tables = {}
            store._versions = {}
            store._min_writers, store._min_readers = {}, {}
            store._has_floor_columns = False
            store.reader_stale_error = None
            store._hydrate_schema_table()
            db.set_authorizer(_authorizer(weakref.ref(store)))
            store.read_only = True
            try:
                store.check_reader_floors()
            except StaleBuildError:
                if raise_on_stale:
                    raise
            store._maint_lock_fd = maint_fd
            return store
        except BaseException:
            if db is not None:
                try:
                    db.close()
                except Exception:  # noqa: BLE001 — preserve original reader failure
                    pass
            os.close(maint_fd)
            raise

    @classmethod
    def memory(cls) -> "Store":
        """The in-memory adapter: the same interface and rules, nothing on disk (tests)."""
        db = sqlite3.connect(":memory:", isolation_level=None, cached_statements=0, check_same_thread=False)
        db.execute("PRAGMA foreign_keys=ON")
        return cls(db, None, _maint_lock_fd=None)

    def enable_foreign_keys(self) -> None:
        """Enforce this connection's declared foreign keys (outside any transaction)."""
        with self._held():
            self._run("PRAGMA foreign_keys=ON")

    def incremental_vacuum(self) -> None:
        """Run ``PRAGMA incremental_vacuum`` outside any transaction (for ``oc_engine_retention.py``)."""
        if getattr(self, "read_only", False):
            raise WriteRefused("a read never writes")
        with self._held():
            if self._read_tx is not None:
                raise StoreError("incremental_vacuum() inside an open read_snapshot()")
            if self._tx is not None:
                raise StoreError("incremental_vacuum() inside an open write transaction")
            self._run("PRAGMA incremental_vacuum").fetchall()

    def _release_maintenance_lock(self, *, suppress_oserror: bool = False) -> None:
        fd = getattr(self, "_maint_lock_fd", None)
        if fd is None:
            return
        self._maint_lock_fd = None
        try:
            os.close(fd)
        except OSError:
            if not suppress_oserror:
                raise

    def close(self) -> None:
        """Close the SQLite connection first, then release its maintenance flock (U8-P9)."""
        with self._held():
            try:
                self.db.close()
            finally:
                self._release_maintenance_lock()

    def __del__(self) -> None:
        try:
            db = getattr(self, "db", None)
            if db is not None:
                db.close()
        except Exception:  # noqa: BLE001 — never raise from collector
            pass
        self._release_maintenance_lock(suppress_oserror=True)

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ schema

    # @beacon[
    #   id=engine-store@Store.schema,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Apply kept schema steps and floors under the module's ownership rule, preserving the already-current fast path. Pending RebuildTable steps bind their table to that owner, turn foreign keys OFF before BEGIN and restore ON after commit, rollback or wake error, all inside _held; the rebuild and floors commit in the same transaction.,
    # ]
    def schema(
        self,
        name: str,
        steps: Sequence,
        *,
        min_writer_version: int = 0,
        min_reader_version: int = 0,
    ) -> int:
        """Apply kept SQL or RebuildTable steps and floors atomically, restoring foreign keys under ``_held``."""
        entry = SCHEMA_CODE_VERSIONS.get(name)
        if entry is None:
            raise StoreError(f"unknown schema name {name!r}: not listed in SCHEMA_CODE_VERSIONS")
        _literal_version, status = entry
        if status != "kept":
            raise StoreError(f"retired schema name {name!r} cannot be applied by Store.schema()")
        module = _module_of(name)
        wanted = len(steps)
        with self._held():
            if not getattr(self, "read_only", False) and self._min_writers.get(name, 0) > wanted:
                raise StaleBuildError(name, self._min_writers[name], wanted)
            if getattr(self, "read_only", False) and self._min_readers.get(name, 0) > wanted:
                raise StaleBuildError(name, self._min_readers[name], wanted, floor_kind="reader")
            if (
                self._versions.get(name, -1) >= wanted
                and self._min_writers.get(name, 0) >= min_writer_version
                and self._min_readers.get(name, 0) >= min_reader_version
            ):
                return self._versions[name]
            rebuilds = [
                step for step in steps[self._versions.get(name, 0):] if isinstance(step, RebuildTable)
            ]
            for step in rebuilds:
                if not self._module_owns_table(module, step.table):
                    raise WriteRefused(f"{module} schema cannot rebuild unowned table {step.table!r}")
            if rebuilds and (self._tx is not None or self._read_tx is not None):
                raise StoreError("a table rebuild inside an open transaction or read snapshot")
            try:
                if rebuilds:
                    self._run("PRAGMA foreign_keys=OFF")
                    if self._run("PRAGMA foreign_keys").fetchone()[0] != 0:
                        raise StoreError("RebuildTable requires PRAGMA foreign_keys=OFF before BEGIN")
                with self.write(module) as tx:
                    row = self._run("SELECT version FROM engine_schema WHERE name=?", (name,)).fetchone()
                    version = row[0] if row else 0
                    disk_writer, disk_reader = self._disk_floors(name)
                    if disk_writer > wanted:
                        raise StaleBuildError(name, disk_writer, wanted)
                    self._in_schema = True
                    try:
                        for step in steps[version:]:
                            if isinstance(step, RebuildTable):
                                self._rebuild_table(tx, step)
                            else:
                                for statement in ([step] if isinstance(step, str) else step):
                                    tx.execute(statement)
                    finally:
                        self._in_schema = False
                    new_version = max(version, wanted)
                    new_writer = max(disk_writer, int(min_writer_version))
                    new_reader = max(disk_reader, int(min_reader_version))
                    if version < wanted or new_writer != disk_writer or new_reader != disk_reader:
                        if self._has_floor_columns:
                            self._run(
                                "INSERT INTO engine_schema(name, version, updated_at, min_writer_version, "
                                "min_reader_version) VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                                "version=excluded.version, updated_at=excluded.updated_at, "
                                "min_writer_version=excluded.min_writer_version, "
                                "min_reader_version=excluded.min_reader_version",
                                (name, new_version, time.time(), new_writer, new_reader),
                            )
                        else:
                            self._run(
                                "INSERT INTO engine_schema(name, version, updated_at) VALUES (?,?,?) "
                                "ON CONFLICT(name) DO UPDATE SET version=excluded.version, "
                                "updated_at=excluded.updated_at",
                                (name, new_version, time.time()),
                            )
            finally:
                if rebuilds:
                    try:
                        self._run("PRAGMA foreign_keys=ON")
                        if self._run("PRAGMA foreign_keys").fetchone()[0] != 1:
                            raise StoreError("failed to restore PRAGMA foreign_keys=ON after RebuildTable")
                    except BaseException:
                        self.close()
                        raise
            self._versions[name] = max(version, wanted)
            self._min_writers[name] = max(self._min_writers.get(name, 0), disk_writer, int(min_writer_version))
            self._min_readers[name] = max(self._min_readers.get(name, 0), disk_reader, int(min_reader_version))
            return self._versions[name]

    def _rebuild_table(self, tx: "Tx", step: RebuildTable) -> None:
        """Redefine one owned table without a rename; the schema transaction rolls back every failed check."""
        if self._run("PRAGMA foreign_keys").fetchone()[0] != 0:
            raise StoreError("RebuildTable requires PRAGMA foreign_keys=OFF")
        fk_rows = self._run("PRAGMA foreign_key_check").fetchall()
        if fk_rows:
            raise StoreError(f"foreign_key_check before rebuilding {step.table}: {[tuple(r) for r in fk_rows]}")

        table = '"' + step.table.replace('"', '""') + '"'
        transient = '"' + (step.table + "__rebuild").replace('"', '""') + '"'
        before_columns = [tuple(row) for row in self._run(f"PRAGMA table_xinfo({table})")]
        columns = ", ".join('"' + row[1].replace('"', '""') + '"' for row in before_columns)
        before_count = self._run(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        inventory_sql = (
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE NOT (type='table' AND name=?) ORDER BY type, name"
        )
        before_inventory = [tuple(row) for row in self._run(inventory_sql, (step.table,))]
        self._run(f"CREATE TABLE {transient} AS SELECT {columns} FROM {table}")
        tx.execute(f"DROP TABLE {table}")
        tx.execute(step.create_sql)
        after_columns = [tuple(row) for row in self._run(f"PRAGMA table_xinfo({table})")]
        if after_columns != before_columns:
            raise StoreError(f"rebuild column mismatch for {step.table}: {after_columns} != {before_columns}")
        tx.execute(f"INSERT INTO {table} ({columns}) SELECT {columns} FROM {transient}")
        self._run(f"DROP TABLE {transient}")
        for statement in step.index_sql:
            tx.execute(statement)
        after_count = self._run(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        if after_count != before_count:
            raise StoreError(f"rebuild row-count mismatch for {step.table}: {after_count} != {before_count}")
        after_inventory = [tuple(row) for row in self._run(inventory_sql, (step.table,))]
        if after_inventory != before_inventory:
            raise StoreError(f"rebuild inventory mismatch for {step.table}: {after_inventory} != {before_inventory}")
        fk_rows = self._run("PRAGMA foreign_key_check").fetchall()
        if fk_rows:
            raise StoreError(f"foreign_key_check after rebuilding {step.table}: {[tuple(r) for r in fk_rows]}")
        integrity = [row[0] for row in self._run(f"PRAGMA integrity_check({table})")]
        if integrity != ["ok"]:
            raise StoreError(f"integrity_check failed for {step.table}: {integrity}")

    # @beacon[
    #   id=engine-store@Store.check_reader_floors,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Live read-only schema-membership and breaking-epoch check for readers: reads EVERY engine_schema row (including pre-v9 stores), first validates every row name against static SCHEMA_CODE_VERSIONS (unconditional StoreError), then checks positive min_reader_version floors against literal code versions (recording reader_stale_error and raising StaleBuildError while leaving the reader open).,
    # ]
    def check_reader_floors(self) -> None:
        """Validate every ``engine_schema`` row's membership in ``SCHEMA_CODE_VERSIONS`` first (``StoreError``),
        then check every positive ``min_reader_version`` floor (``StaleBuildError``)."""
        self.reader_stale_error = None
        with self._held():
            if not getattr(self, "_has_floor_columns", False):
                self._hydrate_schema_table()
            if self._has_floor_columns:
                rows = self._run("SELECT name, min_reader_version FROM engine_schema").fetchall()
            else:
                rows = self._run("SELECT name, 0 AS min_reader_version FROM engine_schema").fetchall()
        # First pass: unconditional unknown-name refusal over EVERY row (never masked by a stale floor).
        for row in rows:
            _static_code_version(row["name"])
        # Second pass: positive reader floors.
        for row in rows:
            floor = int(row["min_reader_version"])
            if floor <= 0:
                continue
            name = row["name"]
            code_version = _static_code_version(name)
            if floor > code_version:
                error = StaleBuildError(name, floor, code_version, floor_kind="reader")
                self.reader_stale_error = error
                raise error

    # ------------------------------------------------------------------ retirement

    def commit_retired_drop(
        self,
        tables: Sequence[str],
        *,
        schema_names: Sequence[str] = (),
        pre_check: Callable[[], None] | None = None,
        on_dropped: Callable[[list[str]], None] | None = None,
    ) -> list[str]:
        """Drop closed-allowlist retired tables and forget their schema versions in ONE trusted transaction."""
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
                raise StoreError(
                    f"foreign_key_check failed after dropping {dropped}: {[tuple(r) for r in fk_rows[:5]]}"
                )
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

    # ------------------------------------------------------------------ write and read

    # @beacon[
    #   id=engine-store@Store.write,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=One writer transaction (BEGIN IMMEDIATE) accepting only one module in MODULES or an exact canonical sorted tuple in ALLOWED_MODULE_COMPOSITIONS (17 static compositions), validating arguments before BEGIN, running _enforce_writer_floors inside outermost BEGIN IMMEDIATE (fencing engine<=10 at floor 11), rolling back on refusal with zero bytes written, and touching 0-byte state.wake post-COMMIT on outermost file-backed state commits (raising StateWakeSignalError on OSError while keeping committed rows; zero R36C-1).,
    # ]
    @contextmanager
    def write(self, module: str | tuple[str, ...]) -> Iterator["Tx"]:
        """One transaction for one module in ``MODULES`` or one exact tuple in ``ALLOWED_MODULE_COMPOSITIONS``."""
        if getattr(self, "read_only", False):
            raise WriteRefused(f"a {module!r} write on a read-only store (Store.reader): nothing was written")
        wanted = _validate_write_module(module)
        wanted_set = frozenset(wanted)
        wanted_label = wanted[0] if len(wanted) == 1 else "+".join(wanted)
        with self._held():
            if self._read_tx is not None:
                raise StoreError(f"a {wanted_label} write inside an open read_snapshot()")
            if self._tx is not None:
                if not (wanted_set <= self._tx.modules):
                    raise StoreError(
                        f"cannot widen open {self._tx.module} transaction to {wanted_label}: "
                        "one module's transaction at a time"
                    )
                prev_tx = self._tx
                child = Tx(self, wanted)
                self._tx = child
                try:
                    yield child
                finally:
                    child._active = False
                    self._tx = prev_tx
                return
            self._run("BEGIN IMMEDIATE")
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
            if self.path is not None and "state" in wanted_set:
                wake_path = self.path.parent / "state.wake"
                try:
                    wake_fd = os.open(wake_path, os.O_CREAT | os.O_WRONLY | os.O_CLOEXEC, 0o644)
                    try:
                        os.utime(wake_fd, None)
                    finally:
                        os.close(wake_fd)
                except OSError as err:
                    raise StateWakeSignalError(
                        f"committed state write, failed to touch {wake_path}: {err}"
                    ) from err

    @contextmanager
    def cutover_write(self) -> Iterator["CutoverTx"]:
        """One trusted transaction solely for ``engine/state/cutover.py`` stage 7c (deleted with it at C7 step 11)."""
        if getattr(self, "read_only", False):
            raise WriteRefused("a read never writes")
        with self._held():
            if self._read_tx is not None:
                raise StoreError("a cutover write inside an open read_snapshot()")
            if self._tx is not None:
                raise StoreError("a cutover write inside an open write transaction")
            self._run("PRAGMA foreign_keys=ON")
            fk_row = self._run("PRAGMA foreign_keys").fetchone()
            if fk_row is None or int(fk_row[0]) != 1:
                raise StoreError("cutover_write requires PRAGMA foreign_keys=ON")
            self._run("BEGIN IMMEDIATE")
            try:
                self._enforce_writer_floors(frozenset({"engine", "state"}))
            except BaseException:
                self._rollback()
                raise
            tx = self._tx = CutoverTx(self)
            try:
                yield tx
            except BaseException:
                tx._active = False
                self._tx = None
                self._rollback()
                raise
            try:
                fk_rows = self._run("PRAGMA foreign_key_check").fetchall()
                if fk_rows:
                    raise StoreError(
                        f"foreign_key_check failed in cutover_write: {[tuple(r) for r in fk_rows[:5]]}"
                    )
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
            self._hydrate_schema_table()

    def read(self, sql: str, args: Sequence = ()) -> list[sqlite3.Row]:
        """Rows of one statement; any write through it is refused."""
        with self._held():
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
        """Share ONE ``sqlite_master`` census across a group of read-only schema probes, opening NO transaction."""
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
        """Every table's name -> CREATE statement, from ONE ``sqlite_master`` read per tx/snapshot/census scope."""
        scopes = getattr(self, "_census_scopes", None)
        tx = self._read_tx or self._tx or (scopes[0] if scopes else None)
        if tx is None:
            return {
                row["name"]: row["sql"]
                for row in self.read("SELECT name, sql FROM sqlite_master WHERE type='table'")
            }
        cached = getattr(self, "_table_census", None)
        if cached is None or cached[0] is not tx:
            cached = (
                tx,
                {
                    row["name"]: row["sql"]
                    for row in self.read("SELECT name, sql FROM sqlite_master WHERE type='table'")
                },
            )
            self._table_census = cached
        return cached[1]

    def table_exists(self, name: str) -> bool:
        """Whether the store carries ``name``, from the one per-snapshot ``tables()`` census."""
        return name in self.tables()

    def table_sql(self, name: str) -> str | None:
        """``name``'s CREATE statement, or ``None``, from the one per-snapshot ``tables()`` census."""
        return self.tables().get(name)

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
        """Read ``engine_schema`` into memory, with or without the floor columns."""
        columns = {row["name"] for row in self._run("PRAGMA table_info(engine_schema)")}
        if "min_writer_version" in columns and "min_reader_version" in columns:
            rows = self._run(
                "SELECT name, version, min_writer_version, min_reader_version FROM engine_schema"
            ).fetchall()
            self._versions = {row["name"]: row["version"] for row in rows}
            self._min_writers = {row["name"]: row["min_writer_version"] for row in rows}
            self._min_readers = {row["name"]: row["min_reader_version"] for row in rows}
            self._has_floor_columns = True
        else:
            self._versions = {
                row["name"]: row["version"]
                for row in self._run("SELECT name, version FROM engine_schema").fetchall()
            }
            self._min_writers, self._min_readers = {}, {}
            self._has_floor_columns = False

    def _disk_floors(self, name: str) -> tuple[int, int]:
        """A schema row's live ``(min_writer_version, min_reader_version)``."""
        if not self._has_floor_columns:
            return 0, 0
        row = self._run(
            "SELECT min_writer_version, min_reader_version FROM engine_schema WHERE name=?",
            (name,),
        ).fetchone()
        return (int(row[0]), int(row[1])) if row is not None else (0, 0)

    def _enforce_writer_floors(self, wanted: frozenset[str]) -> None:
        """Enforce static schema-name membership over EVERY ``engine_schema`` row first (``StoreError``),
        then check positive ``min_writer_version`` floors for ``engine`` and ``wanted`` modules (``StaleBuildError``),
        running strictly inside ``Store.write``'s outermost ``BEGIN IMMEDIATE`` (B2)."""
        if self._has_floor_columns:
            rows = self._run("SELECT name, min_writer_version FROM engine_schema").fetchall()
        else:
            rows = self._run("SELECT name, 0 AS min_writer_version FROM engine_schema").fetchall()
        for row in rows:
            _static_code_version(row["name"])
        for row in rows:
            floor = int(row["min_writer_version"])
            if floor <= 0:
                continue
            name = row["name"]
            if name != "engine" and name.split(".", 1)[0] not in wanted:
                continue
            code_version = _static_code_version(name)
            if floor > code_version:
                raise StaleBuildError(name, floor, code_version)

    @contextmanager
    def _held(self) -> Iterator[None]:
        """The store's one re-entrant lock, around every use of its connection and internal state."""
        if not self._lock.acquire(timeout=LOCK_SECONDS):
            raise StoreError(
                f"the store stayed in use by another thread for {LOCK_SECONDS:g} s: refused, nothing done "
                "(a thread holding the store must never wait on another thread that needs it)"
            )
        try:
            yield
        finally:
            self._lock.release()

    @staticmethod
    def _module_owns_table(module: str, table: str) -> bool:
        exact = _EXACT_MODULE_TABLES.get(module)
        if exact is not None:
            return table in exact
        return table.startswith(f"{module}_")

    @classmethod
    def _any_module_owns_table(cls, modules: tuple[str, ...], table: str) -> bool:
        return any(cls._module_owns_table(m, table) for m in modules)

    @staticmethod
    def _describe_modules(modules: tuple[str, ...]) -> str:
        parts = []
        for m in modules:
            exact = _EXACT_MODULE_TABLES.get(m)
            if exact is not None:
                parts.append(f"{m}({', '.join(sorted(exact))})")
            else:
                parts.append(f"{m}_*")
        return ", ".join(parts)

    def _deny_target(self, modules: tuple[str, ...], target: str) -> int:
        if len(modules) == 1:
            return self._deny(
                f"module {modules[0]!r} may write only {self._describe_modules(modules)} tables, not {target}"
            )
        mods = "+".join(modules)
        return self._deny(
            f"modules {mods!r} may write only {self._describe_modules(modules)} tables, not {target}"
        )

    def _authorize(self, action, arg1, arg2, db_name, source):
        mode = self._mode
        if mode is _TRUSTED or action in _READS:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA:
            if arg1 in _READ_PRAGMAS and (arg2 is None or arg1 in _INTROSPECTION_PRAGMAS):
                return sqlite3.SQLITE_OK
            if (
                arg1 == "quick_check"
                and getattr(self, "_in_schema", False)
                and isinstance(mode, tuple)
                and isinstance(arg2, str)
                and self._any_module_owns_table(mode, arg2)
            ):
                return sqlite3.SQLITE_OK
            return self._deny(f"PRAGMA {arg1} belongs to the store")
        if mode is _READ_ONLY:
            return self._deny("a read never writes")

        modules: tuple[str, ...] = mode
        in_schema = getattr(self, "_in_schema", False)

        if db_name == "temp" and in_schema and isinstance(arg1, str) and arg1.startswith("sqlite_"):
            return sqlite3.SQLITE_OK

        schema_column_drop = (
            action == sqlite3.SQLITE_ALTER_TABLE
            and in_schema
            and arg1 == "main"
            and isinstance(db_name, str)
            and bool(db_name)
        )
        if db_name not in (None, "main") and not schema_column_drop:
            return self._deny(f"the store has one database (not {db_name})")

        # Table-only actions (INSERT, UPDATE, DELETE, CREATE_TABLE, CREATE_VIEW, ALTER_TABLE, schema DROP_TABLE).
        table_arg_idx = _TABLE_ONLY_ACTIONS.get(action)
        if table_arg_idx is None and in_schema:
            table_arg_idx = _SCHEMA_TABLE_ONLY_ACTIONS.get(action)
        if table_arg_idx is not None:
            target = (arg1, arg2)[table_arg_idx] or ""
            if target.startswith("sqlite_"):
                return sqlite3.SQLITE_OK
            if not self._any_module_owns_table(modules, target):
                return self._deny_target(modules, target)
            return sqlite3.SQLITE_OK

        # Object+table actions (CREATE_INDEX, CREATE_TRIGGER, DROP_TRIGGER, schema DROP_INDEX).
        if action in _OBJECT_TABLE_ACTIONS or (in_schema and action in _SCHEMA_OBJECT_TABLE_ACTIONS):
            obj = arg1 or ""
            table = arg2 or ""
            if table.startswith("sqlite_") and obj.startswith("sqlite_"):
                return sqlite3.SQLITE_OK
            for m in modules:
                exact = _EXACT_MODULE_TABLES.get(m)
                if exact is not None:
                    if table in exact:
                        if action == sqlite3.SQLITE_CREATE_INDEX and obj:
                            self._stmt_created_indexes.add(obj)
                        return sqlite3.SQLITE_OK
                else:
                    if table.startswith(f"{m}_") and (obj.startswith("sqlite_") or obj.startswith(f"{m}_")):
                        if action == sqlite3.SQLITE_CREATE_INDEX and obj:
                            self._stmt_created_indexes.add(obj)
                        return sqlite3.SQLITE_OK
            return self._deny_target(modules, table if not self._any_module_owns_table(modules, table) else obj)

        # SQLITE_REINDEX: authorize exact-table modules ONLY via (a) _stmt_created_indexes and
        # (b) pre-prepare sqlite_master index -> tbl_name lookup (checked BEFORE any sqlite_ skip so
        # sqlite_autoindex_* on another module's table cannot bypass ownership; no <owned_table>_* prefix heuristic).
        if action == sqlite3.SQLITE_REINDEX:
            idx = arg1 or ""
            if idx in self._stmt_created_indexes:
                return sqlite3.SQLITE_OK
            tbl = self._reindex_index_tables.get(idx)
            if tbl is not None:
                if self._any_module_owns_table(modules, tbl):
                    return sqlite3.SQLITE_OK
                return self._deny_target(modules, idx)
            if idx.startswith("sqlite_"):
                return sqlite3.SQLITE_OK
            for m in modules:
                if m not in _EXACT_MODULE_TABLES and idx.startswith(f"{m}_"):
                    return sqlite3.SQLITE_OK
            return self._deny_target(modules, idx)

        return self._deny("only inserts, updates, deletes and additive DDL on the module's own tables")

    def _deny(self, why: str) -> int:
        self._denied = why
        return sqlite3.SQLITE_DENY

    def _execute(self, mode, sql: str, args: Sequence, refused: str, many: bool = False):
        """Every statement runs here, under ``mode``'s rule and the store's lock."""
        with self._held():
            reindex_map: dict[str, str] = {}
            if isinstance(mode, tuple) and "reindex" in sql.lower():
                prev_for_lookup = self._mode
                self._mode = _TRUSTED
                try:
                    reindex_map = {
                        row[0]: row[1]
                        for row in self.db.execute(
                            "SELECT name, tbl_name FROM sqlite_master WHERE type='index' AND tbl_name IS NOT NULL"
                        ).fetchall()
                    }
                finally:
                    self._mode = prev_for_lookup
            previous, self._mode, self._denied = self._mode, mode, None
            self._stmt_created_indexes = set()
            self._reindex_index_tables = reindex_map
            try:
                return self.db.executemany(sql, args) if many else self.db.execute(sql, args)
            except sqlite3.DatabaseError:
                if self._denied:
                    raise WriteRefused(f"{refused}: {self._denied}") from None
                raise
            finally:
                self._mode = previous
                self._stmt_created_indexes = set()
                self._reindex_index_tables = {}

    def _run(self, sql: str, args: Sequence = ()):
        """The store's own statements (its tables, transaction control): trusted."""
        return self._execute(_TRUSTED, sql, args, "the store")

    def _rollback(self) -> None:
        with self._held():
            if self.db.in_transaction:
                self._run("ROLLBACK")

    @contextmanager
    def _own(self) -> Iterator[None]:
        """One short trusted transaction of the store's own, under the lock from ``BEGIN`` to ``COMMIT``."""
        with self._held():
            if self._read_tx is not None:
                raise StoreError("a store-owned transaction inside an open read_snapshot()")
            if self._tx is not None:
                raise StoreError("a store-owned transaction inside an open write transaction")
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

    def tables(self) -> dict[str, str]:
        """Every table's name -> CREATE statement, from the open snapshot's one per-snapshot census."""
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
    """One open transaction, scoped to one module in ``MODULES`` or one exact tuple in ``ALLOWED_MODULE_COMPOSITIONS``."""

    def __init__(self, store: Store, modules: str | tuple[str, ...]):
        mods = (modules,) if isinstance(modules, str) else tuple(modules)
        self.store = store
        self._modules_tuple: tuple[str, ...] = mods
        self.modules: frozenset[str] = frozenset(mods)
        self.module: str = mods[0] if len(mods) == 1 else "+".join(mods)
        self._active: bool = True

    def execute(self, sql: str, args: Sequence = ()) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(self._modules_tuple, sql, args, f"{self.module} write refused")

    def executemany(self, sql: str, rows: Sequence[Sequence]) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(self._modules_tuple, sql, rows, f"{self.module} write refused", many=True)

    def _open(self) -> None:
        if not self._active or self.store._tx is not self:
            raise StoreError("this transaction has ended")


class CutoverTx:
    """One trusted transaction handle used solely by ``engine/state/cutover.py`` stage 7c (deleted at C7 step 11)."""

    def __init__(self, store: Store):
        self.store = store
        self.modules: frozenset[str] = frozenset()
        self.module: str = "cutover"
        self._active: bool = True

    def execute(self, sql: str, args: Sequence = ()) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(_TRUSTED, sql, args, "cutover write refused")

    def executemany(self, sql: str, rows: Sequence[Sequence]) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(_TRUSTED, sql, rows, "cutover write refused", many=True)

    def _open(self) -> None:
        if not self._active or self.store._tx is not self:
            raise StoreError("this cutover transaction has ended")
