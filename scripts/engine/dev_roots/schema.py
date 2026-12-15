"""F2 dev_roots schema (Design §3.9.10): single-module dev_roots table and program/state index."""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "dev_roots"

DEV_ROOTS_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS dev_roots (
            root_path TEXT PRIMARY KEY,
            program TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('worktree', 'scratch', 'clone')),
            repo_path TEXT,
            state TEXT NOT NULL CHECK (state IN ('active', 'removed')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            removed_at TEXT,
            removed_by TEXT,
            CHECK (
                (kind = 'worktree' AND repo_path IS NOT NULL)
                OR (kind != 'worktree' AND repo_path IS NULL)
            ),
            CHECK (
                (state = 'active' AND removed_at IS NULL AND removed_by IS NULL)
                OR (state = 'removed' AND removed_at IS NOT NULL AND removed_by IS NOT NULL)
            )
        )""",
        "CREATE INDEX IF NOT EXISTS dev_roots_program_state_idx ON dev_roots(program, state)",
    ),
)


# @beacon[
#   id=engine.dev_roots.schema@ensure,
#   slice_labels=opc-engine-stores,opc-trim,opc-data-map,
#   kind=ast,
#   comment=Applies the single-module F2 dev_roots kept schema (dev_roots table, worktree/state CHECK constraints, dev_roots_program_state_idx) via Store.schema('dev_roots', ...) with writer/reader floors at 1 and zero state write pairs.,
# ]
def ensure(store: Store) -> int:
    """Apply the single-module F2 `dev_roots` schema and return its version."""
    return store.schema(SCHEMA_NAME, DEV_ROOTS_SCHEMA, min_writer_version=1, min_reader_version=1)
