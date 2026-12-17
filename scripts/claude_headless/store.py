"""Minimal inline SQLite WAL opener for host.sqlite3 (Destination 2, Unit 3 U3-P2).

Owns strictly the two restart-lifecycle tables (`restart_operations` and `restart_drained_streams`)
under plain inline ``PRAGMA synchronous=FULL`` with ``PRAGMA foreign_keys=ON`` and ``0o600`` private
file permissions, plus single-transaction removal of all 27 legacy host tables.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
from typing import Iterator

HOST_WAL_LIMIT = 64 * 1024 * 1024

KEPT_TABLES: tuple[str, ...] = (
    "restart_operations",
    "restart_drained_streams",
)

# Exact 27 legacy tables dropped at U3-P2: 12 design-§1 state copies + 15 legacy mechanism tables incl. meta.
LEGACY_TABLES: tuple[str, ...] = (
    # 12 design-§1 copies
    "sessions",
    "receipts",
    "controls",
    "agy_sessions",
    "agy_sends",
    "agy_versions",
    "agy_cards",
    "agy_backfill",
    "agy_live",
    "agy_delivery",
    "stream_ends",
    "agy_sources",
    # 15 legacy mechanism tables including meta
    "quota_checks",
    "observer_recoveries",
    "recoveries",
    "observations",
    "background_task_inputs",
    "agenda",
    "escalations",
    "results",
    "agy_events",
    "agy_event_order",
    "agy_meta",
    "cards",
    "catalog_meta",
    "workflowy_invocations",
    "meta",
)

SCHEMA_SQL: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS restart_operations (
        operation_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK(kind IN ('start','warm','account','compact')),
        target_commit TEXT NOT NULL,
        warm_after_compact INTEGER NOT NULL DEFAULT 0,
        account_target TEXT,
        selection_answer TEXT,
        old_host_pid INTEGER,
        old_host_pid_start INTEGER,
        old_host_boot_id TEXT,
        old_host_drained INTEGER NOT NULL DEFAULT 0,
        new_host_pid INTEGER,
        new_host_pid_start INTEGER,
        new_host_boot_id TEXT,
        phase TEXT NOT NULL CHECK(phase IN (
            'planned','stopping_old','old_stopped','compacting',
            'starting_new','completed','aborted','failed_uncertain'
        )),
        error TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS restart_drained_streams (
        operation_id TEXT NOT NULL REFERENCES restart_operations(operation_id),
        session_id TEXT NOT NULL,
        generation INTEGER NOT NULL,
        PRIMARY KEY (operation_id, session_id, generation)
    )""",
)


def sync_directory(path: str | os.PathLike) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_dir(path: str | os.PathLike) -> Path:
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.is_symlink() or target.stat().st_uid != os.getuid():
        raise ValueError("state directory must be owned, not a symlink")
    target.chmod(0o700)
    sync_directory(target)
    sync_directory(target.parent)
    return target


def private_file(path: str | os.PathLike, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    sync_directory(Path(path).parent)


# @beacon[
#   id=opc@ClaudeEventStore,
#   slice_labels=opc-basic,opc-host-store,
#   kind=ast,
#   comment=Plain inline PRAGMA synchronous=FULL WAL opener for host.sqlite3 holding strictly restart_operations and restart_drained_streams (zero meta or display-quota tables, group sync deleted), PRAGMA table_info legacy-table probe (temporary until C7 step 11), and one-transaction 27-table legacy drop.,
# ]
class Store:
    """Sole opener and schema manager for ``host.sqlite3`` under plain inline ``PRAGMA synchronous=FULL``."""

    def __init__(self, root: str | os.PathLike) -> None:
        self.root = private_dir(root)
        self.path = self.root / "host.sqlite3"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        try:
            self.path.chmod(0o600)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
            if self.db.execute("PRAGMA page_count").fetchone()[0] == 0:
                self.db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute(f"PRAGMA journal_size_limit={HOST_WAL_LIMIT}")
            self.db.execute("PRAGMA synchronous=FULL")
            self.ensure_schema()
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run one immediate SQLite write transaction, committing on return or rolling back on error."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def ensure_schema(self) -> None:
        """Idempotently create ``restart_operations`` and ``restart_drained_streams``."""
        with self.transaction():
            for statement in SCHEMA_SQL:
                self.db.execute(statement)

    def present_legacy_tables(self) -> tuple[str, ...]:
        """Return the subset of LEGACY_TABLES currently present in host.sqlite3 (via PRAGMA table_info)."""
        present: list[str] = []
        for table in LEGACY_TABLES:
            if self.db.execute(f'PRAGMA table_info("{table}")').fetchone() is not None:
                present.append(table)
        return tuple(present)

    def drop_legacy_tables(self) -> tuple[str, ...]:
        """Drop all 27 legacy host tables (including ``meta``) in one transaction."""
        with self.transaction():
            for table in LEGACY_TABLES:
                self.db.execute(f'DROP TABLE IF EXISTS "{table}"')
        return LEGACY_TABLES

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
