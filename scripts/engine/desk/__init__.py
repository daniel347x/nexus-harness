"""Desk's additive foundation. Range 2 adds delivery, migration and sweep without changing these exports."""
from .schema import DESK_SCHEMA, PROTOCOL_VERSION, SCHEMA_NAME, ensure
from .store import (
    Desk, OfferWithdrawn, DeliveryFenced, CutoverNotLive, CutoverBlocked,
    ruling_to_dict, canonical_l5_payload_sha256, seq_chain_hash, VALIDITY_SQL,
)

__all__ = [
    "Desk", "OfferWithdrawn", "DeliveryFenced", "CutoverNotLive", "CutoverBlocked",
    "DESK_SCHEMA", "PROTOCOL_VERSION", "SCHEMA_NAME", "ensure", "ruling_to_dict",
    "canonical_l5_payload_sha256", "seq_chain_hash", "VALIDITY_SQL",
]

from .delivery import DeliverySeam, DeliveryOutcome, is_standing_role_target, standing_role_guard
from .migrate import import_legacy, ImportSummary, is_old_standing_role
from .sweep import sweep, SweepReport

__all__ += [
    "DeliverySeam", "DeliveryOutcome", "is_standing_role_target", "standing_role_guard",
    "import_legacy", "ImportSummary", "is_old_standing_role", "sweep", "SweepReport",
]
