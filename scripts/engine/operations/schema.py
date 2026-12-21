"""Kept `operations` Store module DDL (F8, Unit 8 O0, Design §5.1 & §11.5; lifecycle rev 7 [ap:PA86LX]).

Owns strictly the ten tables registered in `engine.store._EXACT_MODULE_TABLES["operations"]`
and two declared secondary indexes:
- `opencode_restart_runs` (+ `opencode_restart_runs_state`)
- `opencode_restart_requests` (+ `opencode_restart_requests_state_id`)
- `standing_stand_downs`
- `program_waits`
- `delete_guard_mode`
- `backup_deadlines`
- `archive_targets`
- `program_archives`
- `halt_recovery_sessions`
- `lifecycle_dispositions` (additive step 2, floors 1/1)

Zero SQL defaults, zero triggers, zero WITHOUT ROWID tables.
"""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "operations"

# @beacon[
#   id=engine.operations.schema@OPERATIONS_SCHEMA,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Kept operations v2 DDL (F8, Design §5.1 & §11.5; lifecycle rev 7 [ap:PA86LX]): step 1 creates the 9 locked tables and 2 secondary indexes; additive step 2 adds lifecycle_dispositions(session PK, generation NOT NULL >= 1, disposition settled|kept, reason non-blank, decided_by, decided_at) while preserving floors 1/1 with zero SQL defaults and zero triggers.,
# ]
OPERATIONS_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS opencode_restart_runs (
            id TEXT PRIMARY KEY,
            boot_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('started', 'completed', 'refused', 'not known')),
            started_at REAL NOT NULL,
            finished_at REAL,
            answer_json TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS opencode_restart_runs_state ON opencode_restart_runs(state)",
        """CREATE TABLE IF NOT EXISTS opencode_restart_requests (
            id TEXT PRIMARY KEY,
            requested_by TEXT NOT NULL REFERENCES sessions(id),
            requested_at REAL NOT NULL,
            admission_state TEXT NOT NULL CHECK (admission_state IN ('waiting', 'ready', 'assigned', 'cancelled')),
            ready_at REAL,
            stop_generation INTEGER,
            run_id TEXT REFERENCES opencode_restart_runs(id),
            cancelled_at REAL,
            cancelled_by TEXT,
            cancel_reason TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS opencode_restart_requests_state_id ON opencode_restart_requests(admission_state, id)",
        """CREATE TABLE IF NOT EXISTS standing_stand_downs (
            seat TEXT PRIMARY KEY CHECK (seat IN ('role:inbox', 'role:desk', 'role:allocator')),
            seat_number INTEGER NOT NULL CHECK (seat_number >= 1),
            stood_down_at REAL NOT NULL,
            stood_down_by TEXT NOT NULL REFERENCES sessions(id)
        )""",
        """CREATE TABLE IF NOT EXISTS program_waits (
            program TEXT PRIMARY KEY REFERENCES programs(id),
            waited_on_at REAL NOT NULL,
            waited_on_by TEXT NOT NULL REFERENCES sessions(id)
        )""",
        """CREATE TABLE IF NOT EXISTS delete_guard_mode (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            mode TEXT NOT NULL CHECK (mode IN ('enforce', 'shadow', 'off')),
            version INTEGER NOT NULL CHECK (version >= 1),
            set_at REAL NOT NULL,
            set_by TEXT NOT NULL REFERENCES sessions(id)
        )""",
        """CREATE TABLE IF NOT EXISTS backup_deadlines (
            key TEXT PRIMARY KEY,
            n INTEGER NOT NULL CHECK (n >= 1),
            message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id)
        )""",
        """CREATE TABLE IF NOT EXISTS archive_targets (
            program TEXT PRIMARY KEY REFERENCES programs(id),
            dock TEXT NOT NULL,
            set_by TEXT NOT NULL,
            set_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS program_archives (
            program TEXT PRIMARY KEY REFERENCES programs(id),
            archive_path TEXT NOT NULL,
            archive_sha256 TEXT NOT NULL,
            observed_by TEXT NOT NULL,
            observed_at REAL NOT NULL,
            basis TEXT NOT NULL CHECK (basis IN ('confirmed_delete', 'operator_observed'))
        )""",
        """CREATE TABLE IF NOT EXISTS halt_recovery_sessions (
            incident_id TEXT NOT NULL,
            session_id TEXT NOT NULL REFERENCES sessions(id),
            granted_by TEXT NOT NULL REFERENCES sessions(id),
            granted_at REAL NOT NULL,
            PRIMARY KEY (incident_id, session_id)
        )""",
    ),
    (
        """CREATE TABLE IF NOT EXISTS lifecycle_dispositions (
            session TEXT PRIMARY KEY REFERENCES sessions(id),
            generation INTEGER NOT NULL CHECK (generation >= 1),
            disposition TEXT NOT NULL CHECK (disposition IN ('settled', 'kept')),
            reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
            decided_by TEXT NOT NULL REFERENCES sessions(id),
            decided_at REAL NOT NULL
        )""",
    ),
)


# @beacon[
#   id=engine.operations.schema@ensure,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Applies the kept operations v2 schema (SCHEMA_NAME='operations', OPERATIONS_SCHEMA) with min_writer_version=1 and min_reader_version=1 under Store.write('operations'); idempotent and a no-op when already current.,
# ]
def ensure(store: Store) -> int:
    """Apply `OPERATIONS_SCHEMA` to `store` under module `'operations'` with floors 1/1."""
    return store.schema(
        SCHEMA_NAME,
        OPERATIONS_SCHEMA,
        min_writer_version=1,
        min_reader_version=1,
    )
