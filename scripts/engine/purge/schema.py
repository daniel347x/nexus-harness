"""F2 purge schema (Design §3.9.1): purges, purge_uses, history_captures and their 4 bounded indexes."""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "purge"

PURGE_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS purges (
            target TEXT PRIMARY KEY,
            engine TEXT NOT NULL CHECK (engine IN ('claude', 'opencode', 'antigravity')),
            engine_session_id TEXT,
            state TEXT NOT NULL CHECK (state IN ('pending', 'planned', 'plan_returned', 'deleting', 'withdrawn', 'purged', 'restored')),
            plan_count INTEGER NOT NULL DEFAULT 0 CHECK (plan_count >= 0),
            planned_at TEXT,
            plan_notice_key TEXT,
            archive_path TEXT,
            archive_sha256 TEXT,
            members_json TEXT,
            started_at TEXT,
            started_by TEXT,
            ended_at TEXT,
            why TEXT,
            restored_at TEXT,
            restored_by TEXT,
            CHECK (
                engine != 'antigravity'
                OR (
                    archive_path IS NULL
                    AND archive_sha256 IS NULL
                    AND restored_at IS NULL
                    AND restored_by IS NULL
                    AND state != 'restored'
                )
            ),
            CHECK (state != 'planned' OR plan_notice_key IS NOT NULL),
            CHECK (target NOT LIKE 'foreign:%' OR state NOT IN ('pending', 'planned', 'plan_returned')),
            CHECK (state NOT IN ('deleting', 'purged') OR members_json IS NOT NULL)
        )""",
        """CREATE TABLE IF NOT EXISTS purge_uses (
            use_id TEXT PRIMARY KEY,
            engine TEXT NOT NULL CHECK (engine IN ('claude', 'opencode', 'antigravity')),
            source_native_id TEXT NOT NULL,
            started_session TEXT,
            started_generation INTEGER,
            boot_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('active', 'ended')),
            created_at TEXT NOT NULL,
            ended_at TEXT,
            ended_why TEXT CHECK (ended_why IS NULL OR ended_why IN ('drained', 'failed_start', 'engine_replied', 'gate_refused', 'reboot')),
            CHECK (
                (state = 'active' AND ended_at IS NULL AND ended_why IS NULL)
                OR (state = 'ended' AND ended_at IS NOT NULL AND ended_why IS NOT NULL)
            )
        )""",
        """CREATE TABLE IF NOT EXISTS history_captures (
            session_id TEXT PRIMARY KEY,
            engine TEXT NOT NULL CHECK (engine IN ('antigravity', 'claude', 'opencode')),
            engine_session_id TEXT,
            status TEXT NOT NULL CHECK (status IN ('captured', 'operator_waived')),
            source_path TEXT,
            source_sha256 TEXT,
            source_size INTEGER,
            archive_key TEXT,
            body_sha256 TEXT,
            recorded_at TEXT NOT NULL,
            recorded_by TEXT NOT NULL,
            CHECK (
                (
                    status = 'captured'
                    AND source_path IS NOT NULL
                    AND source_sha256 IS NOT NULL
                    AND source_size IS NOT NULL
                    AND archive_key IS NOT NULL
                    AND body_sha256 IS NOT NULL
                )
                OR (
                    status = 'operator_waived'
                    AND source_path IS NULL
                    AND source_sha256 IS NULL
                    AND source_size IS NULL
                    AND archive_key IS NULL
                    AND body_sha256 IS NULL
                )
            )
        )""",
        "CREATE INDEX IF NOT EXISTS purges_active_idx ON purges(state, target) WHERE state IN ('pending', 'planned', 'withdrawn', 'plan_returned', 'deleting')",
        "CREATE INDEX IF NOT EXISTS purges_native_idx ON purges(engine, engine_session_id) WHERE engine_session_id IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS purge_uses_active_idx ON purge_uses(engine, source_native_id) WHERE state = 'active'",
        "CREATE INDEX IF NOT EXISTS history_captures_native_idx ON history_captures(engine, engine_session_id) WHERE engine_session_id IS NOT NULL",
    ),
)


# @beacon[
#   id=engine.purge.schema@ensure,
#   slice_labels=opc-engine-stores,opc-trim,opc-data-map,
#   kind=ast,
#   comment=Applies the F2 purge kept schema (purges, purge_uses, history_captures, all §3.9.1 CHECK constraints including Antigravity purge-only and 4 bounded partial indexes) via Store.schema('purge', ...) with writer/reader floors at 1.,
# ]
def ensure(store: Store) -> int:
    """Apply the F2 `purge` schema with its 4 partial indexes and return its version."""
    return store.schema(SCHEMA_NAME, PURGE_SCHEMA, min_writer_version=1, min_reader_version=1)
