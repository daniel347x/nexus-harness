"""The program records package (W4-B/W4-C/W4-D): ``prog.records``, ``prog.boom`` and ``prog.bookkeeping`` on one
engine store, plus the one-time cutover importer.

``engine.prog`` is the downstream surface W4-C and W4-D build on: ``ProgRecords`` (the sole ``prog_*`` writer and its
static, reader-safe queries), the frozen dataclasses, the exception taxonomy, the schema constants and ``ensure``;
``Boom`` (W4-C) is the sole writer of the eight ``prog_boom_*`` tables and their CAS command API; ``Bookkeeping``
(W4-D) is the sole writer of the five ``prog.bookkeeping`` tables, its atomic seal hook included.

``ensure(store)`` returns ``{"prog.records": version, "prog.boom": version, "prog.bookkeeping": version}``.

``Bookkeeping.on_program_seal`` is installed as a default ``ProgRecords`` seal hook here, so every
``ProgRecords(store).seal(...)`` — ``oc.sh room seal``, ``oc_seal`` and the acceptance tests — clears the baton and
retires open Conductor items inside the seal's own atomic transaction, without any edit to ``ProgRecords.seal``.
"""
from __future__ import annotations

from functools import wraps
from typing import Any, Sequence

from ..store import ProgError, ProgNotMigrated, Store
from .bookkeeping import (
    BOOKKEEPING_SCHEMA,
    HISTORY_DOCK_PIN_REASON,
    Bookkeeping,
    BookkeepingConflict,
    BookkeepingError,
    BookkeepingInvalid,
    BookkeepingNotFound,
    acquire_bookkeeping_shared_lock,
    render_conductor_state,
)
from .bookkeeping import SCHEMA_NAME as BOOKKEEPING_SCHEMA_NAME
from .boom import (
    AliasConflictError,
    Boom,
    BoomConflictError,
    BoomError,
    BoomNotMigrated,
    OperationConflictError,
)
from .boom import SCHEMA_NAME as BOOM_SCHEMA_NAME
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
    "AliasConflictError", "BOOKKEEPING_SCHEMA", "BOOKKEEPING_SCHEMA_NAME", "BOOM_SCHEMA_NAME", "Bookkeeping",
    "BookkeepingConflict", "BookkeepingError", "BookkeepingInvalid", "BookkeepingNotFound", "Boom",
    "BoomConflictError", "BoomError", "BoomNotMigrated", "HISTORY_DOCK_PIN_REASON", "OperationConflictError",
    "ProgConflict", "ProgError", "ProgInvalidRecord", "ProgNotFound", "ProgNotMigrated", "ProgRecord", "ProgRecords",
    "SealPreview", "SealSummary", "SCHEMA_NAME", "PROG_SCHEMA", "RECORD_KINDS", "WAIT_SUBKINDS", "SEAL_STATES",
    "SEAL_OUTCOMES", "SEAL_REQUEST_STATES", "SEAL_REQUEST_ACTIONS", "acquire_bookkeeping_shared_lock", "ensure",
    "render_conductor_state",
]


def _install_default_bookkeeping_seal_hook() -> None:
    """Prepend ``Bookkeeping.on_program_seal`` to the seal hooks of every ``ProgRecords`` built without an explicit list.

    ``ProgRecords.seal`` runs ``(*self._on_seal_hooks, *on_seal)`` inside ``Store.write(("prog", "seats", "msg",
    "dk"))``; wrapping the constructor keeps that atomicity and leaves ``seal``'s body untouched, so a caller that
    passes its own ``on_seal`` hooks still gets the bookkeeping exit first (exit iv: ``handoff_active = 0`` and every
    open item retired) in the same transaction. Idempotent: a second import never stacks a second hook."""
    original = ProgRecords.__init__
    if getattr(original, "_w4d_bookkeeping_hook", False):
        return

    @wraps(original)
    def __init__(self, store: Store, **kwargs: Any) -> None:
        hooks: Sequence[Any] = kwargs.pop("on_seal_hooks", ()) or ()
        original(self, store, on_seal_hooks=(Bookkeeping.on_program_seal, *hooks), **kwargs)

    __init__._w4d_bookkeeping_hook = True      # type: ignore[attr-defined]
    ProgRecords.__init__ = __init__            # type: ignore[method-assign]


_install_default_bookkeeping_seal_hook()


def ensure(store: Store) -> dict[str, int]:
    """Apply every program sub-schema this package owns:
    ``{"prog.records": version, "prog.boom": version, "prog.bookkeeping": version}``."""
    return {
        SCHEMA_NAME: ProgRecords.ensure(store),
        BOOM_SCHEMA_NAME: Boom.ensure(store),
        BOOKKEEPING_SCHEMA_NAME: Bookkeeping.ensure(store),
    }
