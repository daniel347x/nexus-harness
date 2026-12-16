"""The series relay package: the v2 ``relay_*`` schema and its sole writer ``RelayStore``.

What a caller learns:

- ``SCHEMA_NAME`` / ``RELAY_SCHEMA`` / ``ensure(store)``: the ``"relay"`` module's v2 schema on the engine store
  (sixteen physical ``relay_*`` tables, with ``relay_meta``, owner columns, stall/unknown limits, and ``first_input_*``
  columns dropped and ``attempt_num`` / ``m1_message_id`` / ``back_message_id`` CAS columns added).
- ``RelayStore``: the sole CAS writer of those tables, enforcing ``record_format = 3`` for new series and providing
  stage CAS mutators for ``oc.sh relay step`` with zero ``tx.event`` or out-of-tx reads.
- The exception taxonomy: ``RelayError``, ``RelayConflict``, ``RelayInvalidRecord``, ``RelayLegacyFormat``,
  and ``RelayNotFound``.
"""
from __future__ import annotations

from .schema import RELAY_SCHEMA, SCHEMA_NAME, ensure
from .store import (
    RelayConflict,
    RelayError,
    RelayInvalidRecord,
    RelayLegacyFormat,
    RelayNotFound,
    RelayStore,
)

__all__ = [
    "ensure",
    "RELAY_SCHEMA",
    "RelayConflict",
    "RelayError",
    "RelayInvalidRecord",
    "RelayLegacyFormat",
    "RelayNotFound",
    "RelayStore",
    "SCHEMA_NAME",
]
