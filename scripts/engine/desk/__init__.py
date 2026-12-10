"""Desk's additive foundation plus its one Mail bridge. Range 2 adds migration and sweep without changing these exports."""
from .schema import DESK_SCHEMA, PROTOCOL_VERSION, SCHEMA_NAME, ensure
from .store import (
    Desk, OfferWithdrawn, DeliveryFenced, CutoverNotLive, CutoverBlocked,
    ruling_to_dict, canonical_l5_payload_sha256, seq_chain_hash, VALIDITY_SQL,
    delivery_alert, delivery_valid, message_key, mirror_mail, process_alive, project_delivery_state,
)

__all__ = [
    "Desk", "OfferWithdrawn", "DeliveryFenced", "CutoverNotLive", "CutoverBlocked",
    "DESK_SCHEMA", "PROTOCOL_VERSION", "SCHEMA_NAME", "ensure", "ruling_to_dict",
    "canonical_l5_payload_sha256", "seq_chain_hash", "VALIDITY_SQL",
    "delivery_alert", "delivery_valid", "message_key", "mirror_mail", "process_alive", "project_delivery_state",
]

from .migrate import import_legacy, ImportSummary, is_old_standing_role
from .sweep import sweep, SweepReport

__all__ += [
    "import_legacy", "ImportSummary", "is_old_standing_role", "sweep", "SweepReport",
]
