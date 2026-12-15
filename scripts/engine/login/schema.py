"""Kept `login` module DDL (F1, Design §3.8) in `engine.sqlite3`.

Owns strictly four single-owner tables under `Store.write("login")`:
- `login_selection`: singleton row naming the selected Claude login (`engine = 'claude'`).
- `login_signins`: interactive sign-in timestamps written by `oc.sh claude_accounts login`.
- `login_watch_registry`: singleton row separating enrollment-registry readability from per-login rows.
- `login_watch_health`: per-login observed 4-state watch status (`ready`/`signed_out`/`expired`/`unknown`)
  and verbatim `login_expires_at` (zero delay columns, zero `'expiring'`/`'end_window'`, zero SQL defaults).
"""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "login"

LOGIN_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS login_selection (
            engine TEXT PRIMARY KEY CHECK (engine = 'claude'),
            label TEXT NOT NULL CHECK (length(trim(label)) > 0),
            config_dir TEXT NOT NULL CHECK (length(trim(config_dir)) > 0),
            identity TEXT NOT NULL CHECK (length(trim(identity)) > 0),
            scope TEXT NOT NULL CHECK (length(trim(scope)) > 0),
            version INTEGER NOT NULL CHECK (version >= 1),
            selected_at TEXT NOT NULL CHECK (length(trim(selected_at)) > 0),
            selected_by TEXT NOT NULL CHECK (length(trim(selected_by)) > 0)
        )""",
        """CREATE TABLE IF NOT EXISTS login_signins (
            label TEXT PRIMARY KEY CHECK (length(trim(label)) > 0),
            signed_in_at TEXT NOT NULL CHECK (length(trim(signed_in_at)) > 0),
            signed_in_by TEXT NOT NULL CHECK (length(trim(signed_in_by)) > 0)
        )""",
        """CREATE TABLE IF NOT EXISTS login_watch_registry (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            status TEXT NOT NULL CHECK (status IN ('ready', 'unknown')),
            checked_at TEXT NOT NULL CHECK (length(trim(checked_at)) > 0),
            detail TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS login_watch_health (
            label TEXT PRIMARY KEY CHECK (length(trim(label)) > 0),
            status TEXT NOT NULL CHECK (status IN ('ready', 'signed_out', 'expired', 'unknown')),
            checked_at TEXT NOT NULL CHECK (length(trim(checked_at)) > 0),
            login_expires_at TEXT,
            detail TEXT
        )""",
    ),
)


# @beacon[
#   id=engine-login@ensure,
#   slice_labels=opc-host-store,opc-claude-seats,
#   kind=ast,
#   comment=Applies the kept F1 login module schema (SCHEMA_NAME='login', LOGIN_SCHEMA v1) creating login_selection, login_signins, login_watch_registry, and 4-state login_watch_health (zero delay columns, zero SQL defaults) under Store.write('login').,
# ]
def ensure(store: Store) -> int:
    """Apply `LOGIN_SCHEMA` to `store` under module `'login'` and return the installed version."""
    return store.schema(SCHEMA_NAME, LOGIN_SCHEMA)
