"""Locked F4 device-pairing DDL (`app_pairings`, Store module `"app"`, Design §3.14.2)."""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "app"

# @beacon[
#   id=engine.app.schema@APP_SCHEMA,
#   slice_labels=opc-data-map,opc-stores,opc-pane,
#   kind=ast,
#   comment=One kept app schema step: app_pairings has 13 columns, 4 CHECK constraints (state, requested_door, approved_by, revoked_by, and per-state column invariants), and 4 app-prefixed indexes (code_sha256, partial credential_id, partial credential_sha256, state+requested_at); zero SQL defaults, foreign keys, or triggers.,
# ]
APP_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS app_pairings (
            id TEXT PRIMARY KEY NOT NULL,
            device_label TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('requested', 'approved', 'issued', 'revoked')),
            code_sha256 TEXT NOT NULL,
            credential_id TEXT,
            credential_sha256 TEXT,
            requested_at REAL NOT NULL,
            requested_door TEXT NOT NULL CHECK (
                substr(requested_door, 1, 18) = 'cloudflare_access:'
                OR substr(requested_door, 1, 7) = 'paired:'
                OR requested_door = 'loopback'
            ),
            approved_at REAL,
            approved_by TEXT CHECK (
                approved_by IS NULL OR substr(approved_by, 1, 18) = 'cloudflare_access:'
            ),
            issued_at REAL,
            revoked_at REAL,
            revoked_by TEXT CHECK (
                revoked_by IS NULL
                OR substr(revoked_by, 1, 18) = 'cloudflare_access:'
                OR substr(revoked_by, 1, 7) = 'paired:'
            ),
            CHECK (
                (state = 'requested' AND approved_at IS NULL AND approved_by IS NULL AND issued_at IS NULL AND credential_id IS NULL AND credential_sha256 IS NULL AND revoked_at IS NULL AND revoked_by IS NULL)
                OR (state = 'approved' AND approved_at IS NOT NULL AND approved_by IS NOT NULL AND issued_at IS NULL AND credential_id IS NULL AND credential_sha256 IS NULL AND revoked_at IS NULL AND revoked_by IS NULL)
                OR (state = 'issued' AND approved_at IS NOT NULL AND approved_by IS NOT NULL AND issued_at IS NOT NULL AND credential_id IS NOT NULL AND credential_sha256 IS NOT NULL AND revoked_at IS NULL AND revoked_by IS NULL)
                OR (state = 'revoked' AND revoked_at IS NOT NULL AND revoked_by IS NOT NULL)
            )
        )""",
        "CREATE UNIQUE INDEX IF NOT EXISTS app_pairings_code_sha256 ON app_pairings(code_sha256)",
        "CREATE UNIQUE INDEX IF NOT EXISTS app_pairings_credential_id ON app_pairings(credential_id) WHERE credential_id IS NOT NULL",
        "CREATE UNIQUE INDEX IF NOT EXISTS app_pairings_credential_sha256 ON app_pairings(credential_sha256) WHERE credential_sha256 IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS app_pairings_state_requested_at ON app_pairings(state, requested_at)",
    ),
)


def ensure(store: Store) -> int:
    """Apply the `app` schema with its module-prefixed indexes and return its version."""
    return store.schema(SCHEMA_NAME, APP_SCHEMA)
