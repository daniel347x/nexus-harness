"""The series relay package (Tail Packet 3 §4.1–§4.3): the ``relay_*`` schema, its one writer and the one-time importer.

What a caller learns:

- ``SCHEMA_NAME`` / ``RELAY_SCHEMA`` / ``ensure(store)``: the ``"relay"`` module's schema on the engine store (ten
  physical ``relay_*`` tables plus ``relay_meta``), and its read-only verification on a ``Store.reader()``.
- ``RelayStore``: the sole CAS writer of those tables, with ``is_migrated`` / ``require_migrated`` over
  ``relay_meta['migrated_at']``, ``proc_witness`` owner liveness, the finish/resume/interim transitions and the two
  one-way renderers.
- The exception taxonomy every caller catches: ``RelayError`` and its five subclasses.
- ``migrate(store, …)``: the fail-closed one-time cutover of the legacy ``relay/*.json`` folder in ONE transaction.
"""
from __future__ import annotations

from .migrate import migrate
from .schema import RELAY_SCHEMA, SCHEMA_NAME, ensure
from .store import (
    RelayConflict,
    RelayError,
    RelayInvalidRecord,
    RelayNotFound,
    RelayNotMigrated,
    RelayOwnerAlive,
    RelayStore,
)

__all__ = [
    "ensure", "migrate", "RELAY_SCHEMA", "RelayConflict", "RelayError", "RelayInvalidRecord", "RelayNotFound",
    "RelayNotMigrated", "RelayOwnerAlive", "RelayStore", "SCHEMA_NAME",
]
