"""The program records package (W4-B): ``prog.records`` on one engine store, plus the one-time cutover importer.

``engine.prog`` is the downstream surface W4-C and W4-D build on: ``ProgRecords`` (the sole ``prog_*`` writer and its
static, reader-safe queries), the frozen dataclasses, the exception taxonomy, the schema constants and ``ensure``.

``ensure(store)`` returns ``{"prog.records": version}``: W4-C (``prog.boom``) and W4-D (``prog.bookkeeping``) add their
own sub-schemas to this dict at their merge, with no change here.
"""
from __future__ import annotations

from ..store import ProgError, ProgNotMigrated, Store
from .schema import (
    PROG_SCHEMA,
    RECORD_KINDS,
    SCHEMA_NAME,
    SEAL_OUTCOMES,
    SEAL_REQUEST_ACTIONS,
    SEAL_REQUEST_STATES,
    SEAL_STATES,
    WAIT_SUBKINDS,
)
from .store import (
    ProgConflict,
    ProgInvalidRecord,
    ProgNotFound,
    ProgRecord,
    ProgRecords,
    SealPreview,
    SealSummary,
)

__all__ = [
    "ProgConflict", "ProgError", "ProgInvalidRecord", "ProgNotFound", "ProgNotMigrated", "ProgRecord",
    "ProgRecords", "SealPreview", "SealSummary", "SCHEMA_NAME", "PROG_SCHEMA", "RECORD_KINDS", "WAIT_SUBKINDS",
    "SEAL_STATES", "SEAL_OUTCOMES", "SEAL_REQUEST_STATES", "SEAL_REQUEST_ACTIONS", "ensure",
]


def ensure(store: Store) -> dict[str, int]:
    """Apply every program sub-schema this package owns: ``{"prog.records": version}`` (the W4-C/W4-D seam)."""
    return {SCHEMA_NAME: ProgRecords.ensure(store)}
