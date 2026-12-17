"""Closed Destination 2 message vocabulary and canonical §5.4 address validation (U4-P1).

Owns the closed core message sets (Design §5.1, §5.4, §5.5) and pure syntax validators for
recipients, wakes, deliveries, record Anchor Point handles, namespaced keys, and M-<n> ids.
Reads no engine from any session id and keeps no legacy actor or cutover tables.
"""
from __future__ import annotations

from typing import Any

from anchor_ids import parse_handle

from ..store import StoreError


class MailError(StoreError):
    """Base domain error for Mail operations."""


class InvalidRecipient(MailError):
    """The recipient is not one of Design §5.4's canonical address forms."""


class InvalidEnvelope(MailError):
    """One envelope field is outside its closed vocabulary or malformed."""


class UnauthorizedAction(MailError):
    """The caller is not permitted to perform this Mail action."""


class InvalidTransition(MailError):
    """The requested state change is not legal for this row."""


KINDS: frozenset[str] = frozenset({"steer", "ask", "answer", "ring", "notice", "carry"})
SENDABLE_KINDS: frozenset[str] = frozenset({"steer", "ask", "answer", "ring", "notice"})
DELIVERIES: frozenset[str] = frozenset({"steer", "queue"})
STATES: frozenset[str] = frozenset({"waiting", "passing", "passed", "not known", "returned"})
RETURNED_WHYS: frozenset[str] = frozenset({
    "sealed",
    "session_closed",
    "superseded",
    "dropped",
    "covered",
    "retired",
})
RANG_ON_VALUES: frozenset[str] = frozenset({
    "gone",
    "closed",
    "returned",
    "time",
    "covered:done",
    "covered:partial",
    "covered:failed",
    "covered:halted",
    "covered:waiting",
    "covered:handoff",
})
STANDING_SEATS: frozenset[str] = frozenset({
    "role:primary",
    "role:inbox",
    "role:desk",
    "role:allocator",
})

_CANONICAL_RECIPIENTS = "role:primary|inbox|desk|allocator, program:[ap:<CORE>], or a bare session id"


# @beacon[
#   id=engine-msg-vocab@parse_recipient,
#   slice_labels=opc-mail,opc-addressing,
#   kind=ast,
#   comment=Validate Design §5.4 message recipient syntax (standing seat, bracketed program:[ap:CORE] normalized uppercase via anchor_ids.parse_handle, or bare session id without whitespace or colon); refuses legacy aliases and reads no engine from any session id.,
# ]
def parse_recipient(recipient: str) -> str:
    """Return a canonical Design §5.4 recipient address, or raise InvalidRecipient."""
    if not isinstance(recipient, str) or not recipient or any(ch.isspace() for ch in recipient):
        raise InvalidRecipient(
            f"recipient {recipient!r} must be a non-empty string with no whitespace ({_CANONICAL_RECIPIENTS})"
        )
    if recipient in STANDING_SEATS:
        return recipient
    if recipient.startswith("program:"):
        raw_ap = recipient[len("program:") :]
        if not (raw_ap.lower().startswith("[ap:") and raw_ap.endswith("]")):
            raise InvalidRecipient(
                f"program recipient {recipient!r} must use a bracketed [ap:<CORE>] handle"
            )
        try:
            handle = parse_handle(raw_ap)
        except ValueError:
            raise InvalidRecipient(
                f"program recipient {recipient!r} carries an invalid Anchor Point handle"
            ) from None
        if handle.kind != "ap":
            raise InvalidRecipient(
                f"program recipient {recipient!r} must carry an [ap:<CORE>] handle, got {handle.kind}"
            )
        return f"program:{handle.canonical}"
    if ":" in recipient:
        raise InvalidRecipient(
            f"{recipient!r} is not a canonical recipient address ({_CANONICAL_RECIPIENTS})"
        )
    if recipient.lower() == "manager":
        raise InvalidRecipient(
            f"{recipient!r} is retired; address role:inbox, role:desk, role:primary, or a session id"
        )
    return recipient


def parse_wake(wake: str | None) -> str | None:
    """Validate locked Design §5.5 wake forms admitted by Mail.send (None, now, at:<T>, covered:<id>, gone:<session>)."""
    if wake is None:
        return None
    if not isinstance(wake, str):
        raise InvalidEnvelope(f"wake must be a string or None, got {wake!r}")
    if wake == "now":
        return "now"
    if wake.startswith("at:"):
        if wake[3:].strip():
            return wake
        raise InvalidEnvelope(f"at: wake requires a non-empty time value, got {wake!r}")
    if wake.startswith("covered:"):
        digits = wake[8:]
        if digits.isascii() and digits.isdigit() and int(digits) > 0:
            return wake
        raise InvalidEnvelope(f"covered: wake requires a positive integer message id, got {wake!r}")
    if wake.startswith("gone:"):
        sid = wake[5:]
        if sid and not any(ch.isspace() for ch in sid) and ":" not in sid:
            return wake
        raise InvalidEnvelope(f"gone: wake requires a non-empty session id, got {wake!r}")
    raise InvalidEnvelope(
        f"unsupported wake {wake!r}: Mail.send admits only 'now', 'at:<time>', 'covered:<id>', or 'gone:<session>'"
    )


def parse_delivery(delivery: str | None, *, kind: str, sender: str | None = None) -> str:
    """Resolve explicit or verb-boundary delivery ('queue' for ask / job:oc-base-warm, else 'steer')."""
    if delivery is None:
        return "queue" if (kind == "ask" or sender == "job:oc-base-warm") else "steer"
    if isinstance(delivery, str) and delivery in DELIVERIES:
        return delivery
    raise InvalidEnvelope(f"delivery must be 'steer' or 'queue', got {delivery!r}")


def parse_record_ap(record: str | None) -> str | None:
    """Validate an optional bracketed [ap:CORE] record handle and return canonical uppercase form."""
    if record is None:
        return None
    if not isinstance(record, str) or not (record.lower().startswith("[ap:") and record.endswith("]")):
        raise InvalidEnvelope(f"record must be a bracketed [ap:CORE] handle, got {record!r}")
    try:
        handle = parse_handle(record)
    except ValueError:
        raise InvalidEnvelope(f"record must be a bracketed [ap:CORE] handle, got {record!r}") from None
    if handle.kind != "ap":
        raise InvalidEnvelope(f"record must be an Anchor Point handle, got {record!r}")
    return handle.canonical


def namespace_key(prefix: str, caller: str, key: str) -> str:
    """Namespace a caller-supplied operation key as '<prefix>:<caller>:<key>'."""
    parts: list[str] = []
    for field, value in (("prefix", prefix), ("caller", caller), ("key", key)):
        if not isinstance(value, str) or not value.strip():
            raise InvalidEnvelope(f"{field} must be a non-empty string")
        parts.append(value.strip())
    return f"{parts[0]}:{parts[1]}:{parts[2]}"


def parse_message_id(value: int | str) -> int:
    """Parse a positive integer or 'M-<n>' / '<n>' string into an integer message id."""
    if isinstance(value, bool):
        raise InvalidEnvelope(f"expected positive message id or M-<n>, got {value!r}")
    if isinstance(value, int):
        if value > 0:
            return value
        raise InvalidEnvelope(f"message id must be positive, got {value!r}")
    if isinstance(value, str):
        text = value.strip()
        digits = text[2:] if text[:2].lower() == "m-" else text
        if digits.isascii() and digits.isdigit() and int(digits) > 0:
            return int(digits)
    raise InvalidEnvelope(f"expected positive message id or M-<n>, got {value!r}")
