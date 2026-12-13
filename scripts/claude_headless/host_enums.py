"""Pure standard-library vocabularies and internal values for surviving host control state.

The one-time Neon control transfer accepts historical spaced states; all typed
storage uses canonical snake_case. This module owns no migration or column registry.
"""
# @beacon[
#   id=opc@host_enums,
#   slice_labels=opc-host-store,opc-basic,
#   kind=span,
#   comment=Surviving host control vocabularies, one-time legacy Neon state normalization and worker-prepared typed put values; standard library only, with no dead-table schema or column registry.,
# ]
from dataclasses import dataclass, fields
from typing import Any


CLAUDE_OWNER_STATES = ('host', 'draining', 'unknown', 'gone')
CLAUDE_HOST_STATES = (
    'launching', 'initializing', 'ready', 'input_closing', 'closing', 'exited',
    'exited_draining', 'launch_blocked', 'launch_failed', 'ownership_unknown',
    'mismatch', 'infrastructure_error', 'unknown',
)
CLOSE_STATES = ('none', 'closing', 'closed')
CLAUDE_RECEIPT_STATUSES = (
    'accepted', 'queued', 'acknowledged', 'delivered', 'started', 'completed',
    'cancelled', 'withheld', 'stale', 'uncertain',
)
CLAUDE_CONTROL_KNOWN_STATUSES = (
    'pending', 'success', 'error', 'unknown', 'replied', 'applied', 'no_op_applied',
    'applied_unverified', 'superseded', 'refused', 'unsupported', 'mismatch',
    'withheld', 'uncertain', 'unverified',
)
RECOVERY_STATUSES = (
    'pending', 'scheduled', 'claimed', 'accepted', 'interrupting', 'closing',
    'closed', 'completed', 'blocked', 'cancelled', 'acknowledged', 'halted',
)
OBSERVER_RECOVERY_STATUSES = ('pending', 'resolved')
RESTART_TRANSITIONS = ('pending', 'succeeded', 'failed', 'refused', 'cancelled')
RESTART_PHASES = (
    'waiting', 'settling', 'host_stop_intended', 'old_host_exited', 'applying_target',
    'selector_commit_intended', 'selector_observed', 'start_intended', 'starting',
    'service_ready', 'followup_pending', 'settled', 'recovery_required',
)
RESTART_SERVICE_STATES = ('unchecked', 'starting', 'ready', 'failed', 'unconfirmed')
QUOTA_CHECK_STATUSES = (
    'pending_switch', 'scheduled', 'preparing', 'submitting', 'submitted',
    'sending', 'sent', 'delivery_problem', 'deferred_by_operator', 'cancelled_by_operator',
)
ESCALATION_STATUSES = ('open', 'resolved')
AGY_OWNER_STATES = ('owned', 'unknown', 'gone')
AGY_EXECUTION_STATES = (
    'launching', 'starting', 'initializing', 'ready', 'registered', 'open',
    'closing', 'closed', 'ended', 'exited', 'failed', 'setup_failed',
    'closing_failed_start', 'observer_gap', 'unknown_native_boundary',
)
AGY_CLOSE_PENDING = ('reconstruct', 'setup_failed', 'abandoned')
AGY_RECEIPT_STATUSES = (
    'accepted', 'admitted', 'written', 'responded', 'consumed', 'consumption_unknown',
    'completed', 'not_admitted', 'not_written', 'never_written', 'uncertain',
    'cancelled', 'stale', 'withheld', 'preempted',
)
AGY_DELIVERY_STATES = (
    'retained', 'prepared', 'emitted', 'accepted', 'delivered', 'incomplete', 'unknown', 'compacted',
)
AGY_DELIVERY_ROUTES = (
    'inline', 'injected', 'native_preview', 'unresolved', 'unsupported_text', 'inherited_unresolved',
)
AGY_BATCH_STATES = ('prepared', 'emitted', 'accepted', 'delivered', 'incomplete', 'unknown', 'compacted')
AGY_CONTROL_STATUSES = (
    'pending', 'write_intent', 'written', 'responded', 'accepted', 'not_admitted',
    'permission_decision', 'cancelled', 'failed', 'timeout',
)
OBSERVER_OUTCOMES = ('applied', 'nothing', 'idle', 'error', 'void', 'unavailable')
OBSERVER_REASON_CODES = (
    'more_to_observe', 'prefix_unfinished', 'delivery_observation_pending',
    'own_turn_running_at_exit', 'task_running_at_exit', 'no_transcript_reference',
    'transcript_absent', 'generation_mismatch', 'worker_error', 'boundary_conflict', 'write_failed',
)
HOLD_CODE_BACKGROUND_LEVEL_UNKNOWN = 'background_level_unknown'
AGY_EXECUTION_STATE_ALIASES = {
    'setup failed': 'setup_failed',
    'closing failed start': 'closing_failed_start',
    'observer gap': 'observer_gap',
    'unknown native boundary': 'unknown_native_boundary',
}
AGY_RECEIPT_STATUS_ALIASES = {
    'not admitted': 'not_admitted', 'not written': 'not_written', 'never written': 'never_written',
}
AGY_DELIVERY_ROUTE_ALIASES = {
    'native preview': 'native_preview', 'unsupported text': 'unsupported_text',
}
AGY_CONTROL_STATUS_ALIASES = {
    'write intent': 'write_intent', 'permission decision': 'permission_decision',
    'not admitted': 'not_admitted',
}


def sql_in(values: tuple[str, ...]) -> str:
    """The parenthesized SQL literal list for an internal vocabulary."""
    return '(' + ', '.join("'" + str(value).replace("'", "''") + "'" for value in values) + ')'


def normalize_enum(value, allowed, *, aliases=None, strict=True) -> str | None:
    """Canonical member after aliases; None for None or an unknown non-strict value."""
    if value is None:
        return None
    if isinstance(value, str):
        value = (aliases or {}).get(value, value)
        if value in allowed:
            return value
    if strict:
        raise ValueError('%r is not a member of %r' % (value, tuple(allowed)))
    return None


def normalize_agy_execution_state(value, *, strict: bool = False) -> str | None:
    return normalize_enum(value, AGY_EXECUTION_STATES, aliases=AGY_EXECUTION_STATE_ALIASES, strict=strict)


def normalize_agy_receipt_status(value, *, strict: bool = False) -> str | None:
    return normalize_enum(value, AGY_RECEIPT_STATUSES, aliases=AGY_RECEIPT_STATUS_ALIASES, strict=strict)


def normalize_agy_delivery_route(value, *, strict: bool = False) -> str | None:
    return normalize_enum(value, AGY_DELIVERY_ROUTES, aliases=AGY_DELIVERY_ROUTE_ALIASES, strict=strict)


def normalize_agy_control_status(value, *, strict: bool = False) -> str | None:
    return normalize_enum(value, AGY_CONTROL_STATUSES, aliases=AGY_CONTROL_STATUS_ALIASES, strict=strict)


def is_more_to_observe(facts: dict | None) -> bool:
    """Pending typed observer work, including its historical prose spelling."""
    return bool(isinstance(facts, dict) and facts.get('pending') and (
        facts.get('reason_code') == 'more_to_observe' or
        facts.get('reason_code') is None and facts.get('reason') == 'more to observe'))


class _Record:
    def to_dict(self) -> dict:
        return {field.name: getattr(self, field.name) for field in fields(self)}


@dataclass(frozen=True)
class AgyEncodedPut(_Record):
    """One worker-prepared typed Neon control row, canonical public text and launch facts."""
    kind: str
    host_uuid: str
    key: str
    text: str
    facts: Any
    cols: dict[str, Any] | None = None


@dataclass(frozen=True)
class SettlementHold(_Record):
    code: str
    explanation: str
    advisory: bool


@dataclass(frozen=True)
class EnvelopeReason(_Record):
    code: str
    names: tuple[str, ...] = ()
    text: str = ''


@dataclass(frozen=True)
class CollectionRefusal(_Record):
    code: str
    text: str
    reasons: tuple[EnvelopeReason, ...] = ()


@dataclass(frozen=True)
class ObserverVerdict(_Record):
    outcome: str
    reason_code: str | None
    detail: str | None
    generation: int
    transcript: str | None = None


@dataclass(frozen=True)
class InjectedFrameRef(_Record):
    result_id: str
    index: int
