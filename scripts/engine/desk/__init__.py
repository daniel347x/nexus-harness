"""Desk v4 authority facade, breaking schema, and F6 extension fillers (Destination 2, U8-P8)."""
from .fillers import (
    ALLOWED_SCHEDULED_SEATS,
    REQUIRED_SCHEDULED_SEATS,
    build_f6_fillers,
    x8_start_run,
    x14_scheduled_wake,
    x18_answer_custodian,
)
from .schema import DESK_SCHEMA, DeskMigrationBlocked, SCHEMA_NAME, ensure
from .store import (
    CARDS_OR_SHOWN_SQL,
    FATE_STATES,
    Desk,
    DeskError,
    canonical_l5_payload_sha256,
    hydrate_rulings,
    ruling_to_dict,
    seq_chain_hash,
)

__all__ = [
    "ALLOWED_SCHEDULED_SEATS",
    "CARDS_OR_SHOWN_SQL",
    "DESK_SCHEMA",
    "Desk",
    "DeskError",
    "DeskMigrationBlocked",
    "FATE_STATES",
    "REQUIRED_SCHEDULED_SEATS",
    "SCHEMA_NAME",
    "build_f6_fillers",
    "canonical_l5_payload_sha256",
    "ensure",
    "hydrate_rulings",
    "ruling_to_dict",
    "seq_chain_hash",
    "x8_start_run",
    "x14_scheduled_wake",
    "x18_answer_custodian",
]
