"""Schema for Store module ``"proxy"`` (F3 R11/H8 ``proxy_exchanges``, Design §3.10.5)."""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "proxy"

# @beacon[
#   id=engine.proxy.schema@PROXY_SCHEMA,
#   slice_labels=opc-data-map,opc-stores,opc-proxy-plugins,
#   kind=ast,
#   comment=Store module 'proxy' schema v1 DDL (Design §3.10.5 R11/H8): 13-column proxy_exchanges table with exact locked CHECK constraints, zero SQL defaults/FKs/triggers, and three proxy_*-prefixed indexes (session, account, retention).,
# ]
PROXY_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS proxy_exchanges (
            exchange_id TEXT PRIMARY KEY,
            session_id TEXT,
            route TEXT NOT NULL,
            requested_model TEXT,
            response_model TEXT,
            wire_account_id TEXT,
            wire_account_kind TEXT CHECK (
                (wire_account_id IS NULL) = (wire_account_kind IS NULL)
                AND (wire_account_kind IS NULL OR wire_account_kind IN ('chatgpt_account_id', 'opencode_credential_id'))
            ),
            state TEXT NOT NULL CHECK (state IN ('forwarded', 'completed', 'failed')),
            http_status INTEGER CHECK ((state = 'completed') = (http_status IS NOT NULL)),
            stream_outcome TEXT CHECK (
                (state = 'completed') = (stream_outcome IS NOT NULL)
                AND (stream_outcome IS NULL OR stream_outcome IN ('normal_end', 'read_error', 'write_error', 'unknown'))
            ),
            error_type TEXT CHECK ((state = 'failed') = (error_type IS NOT NULL)),
            forwarded_at TEXT NOT NULL,
            ended_at TEXT CHECK ((state = 'forwarded') = (ended_at IS NULL))
        )""",
        "CREATE INDEX IF NOT EXISTS proxy_exchanges_session_idx "
        "ON proxy_exchanges(session_id, exchange_id) WHERE session_id IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS proxy_exchanges_account_idx "
        "ON proxy_exchanges(wire_account_id, ended_at) WHERE wire_account_id IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS proxy_exchanges_retention_idx "
        "ON proxy_exchanges(COALESCE(ended_at, forwarded_at))",
    ),
)


def ensure(store: Store) -> int:
    """Install Store module ``"proxy"`` schema v1 inside ``store``."""
    return store.schema(SCHEMA_NAME, PROXY_SCHEMA)
