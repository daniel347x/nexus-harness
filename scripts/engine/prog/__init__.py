"""The retained program package (Unit 5 U5-P12): ``prog.boom``, ``prog.cards``, ``prog.reports``, ``prog.records``.

``engine.prog`` exports only the retained ``prog`` schema constants, exception taxonomy, ``Boom``,
``ProgRecord``, ``ProgRecords``, and ``ensure(store)``.

``ensure(store)`` applies only the four kept program sub-schemas — ``prog.boom``, ``prog.cards``,
``prog.reports``, and ``prog.records`` (applied last so its Step 3 writer floor applies cleanly on a fresh store) —
returning ``{"prog.records": v, "prog.boom": v, "prog.cards": v, "prog.reports": v}``.
"""
from __future__ import annotations

from ..store import ProgConflict, ProgError, ProgInvalidRecord, ProgNotFound, ProgNotMigrated, Store
from .boom import (
    AliasConflictError,
    Boom,
    BoomConflictError,
    BoomError,
    BoomWakeSignalError,
    OperationConflictError,
)
from .boom import SCHEMA_NAME as BOOM_SCHEMA_NAME
from .cards import SCHEMA_NAME as CARDS_SCHEMA_NAME
from .cards import ensure as _ensure_cards
from .reports import SCHEMA_NAME as REPORTS_SCHEMA_NAME
from .reports import ensure as _ensure_reports
from .schema import (
    EXTENDED_KINDS,
    MIN_READER_VERSION,
    MIN_WRITER_VERSION,
    PROG_SCHEMA,
    RECORD_KINDS,
    SCHEMA_NAME,
)
from .store import ProgRecord, ProgRecords

__all__ = [
    "AliasConflictError",
    "BOOM_SCHEMA_NAME",
    "Boom",
    "BoomConflictError",
    "BoomError",
    "BoomWakeSignalError",
    "CARDS_SCHEMA_NAME",
    "EXTENDED_KINDS",
    "MIN_READER_VERSION",
    "MIN_WRITER_VERSION",
    "OperationConflictError",
    "PROG_SCHEMA",
    "ProgConflict",
    "ProgError",
    "ProgInvalidRecord",
    "ProgNotFound",
    "ProgNotMigrated",
    "ProgRecord",
    "ProgRecords",
    "RECORD_KINDS",
    "REPORTS_SCHEMA_NAME",
    "SCHEMA_NAME",
    "Store",
    "ensure",
]


def ensure(store: Store) -> dict[str, int]:
    """Apply only the four kept program sub-schemas: ``prog.boom``, ``prog.cards``, ``prog.reports``, ``prog.records``."""
    boom_v = Boom.ensure(store)
    cards_v = _ensure_cards(store)
    reports_v = _ensure_reports(store)
    records_v = ProgRecords.ensure(store)
    return {
        SCHEMA_NAME: records_v,
        BOOM_SCHEMA_NAME: boom_v,
        CARDS_SCHEMA_NAME: cards_v,
        REPORTS_SCHEMA_NAME: reports_v,
    }
