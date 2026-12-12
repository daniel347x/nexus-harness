"""The mailbox's closed vocabulary (W2-A §6.3 item 1): one actor file, canonical recipients and envelopes.

``config/actors.toml`` is read once through a cached loader and exposed as immutable frozensets, so an unknown
authority, sender actor, sender class, author kind or policy kind is refused before any row is written.
``parse_recipient`` is the mailbox's canonical-address gate: exactly five forms (``manager``, ``role:<name>``,
``program:[ap:<CORE>]``, ``socket:[ap:<CORE>]`` and ``session:<full id>``), never a bare UUID and never a shortened
session id. ``validate_envelope`` checks every closed field and returns the normalized values ``Mail.send`` stores.
"""
from __future__ import annotations

from collections.abc import Sequence as _SequenceABC
import functools
import json
from pathlib import Path
import re
from typing import Any, Iterable

from ..store import StoreError


class MailError(StoreError):
    """Base domain error for mailbox operations."""


class InvalidRecipient(MailError):
    """The recipient is not one of the five canonical address forms."""


class InvalidEnvelope(MailError):
    """One envelope field is outside its closed vocabulary or malformed."""


class UnauthorizedAction(MailError):
    """The caller is not permitted to change this mailbox state."""


class InvalidTransition(MailError):
    """The requested state change is not legal for this row."""


class MailNotLive(MailError):
    """Mail authority cutover_state is not (1, 'live'); CLI callers exit 75 (EX_TEMPFAIL)."""


class CutoverBlocked(MailError):
    """A W2-C pre-flip cutover gate refused execution (CLI exit 4)."""


ACTORS_FILE = Path(__file__).resolve().parents[3] / "config" / "actors.toml"


def _values(payload: dict, table: str) -> tuple[str, ...]:
    section = payload.get(table)
    if not isinstance(section, dict) or not isinstance(section.get("values"), list):
        raise ValueError(f"{ACTORS_FILE}: [{table}] values must be a list of strings")
    values = tuple(section["values"])
    if not all(isinstance(value, str) and value for value in values):
        raise ValueError(f"{ACTORS_FILE}: [{table}] values must be non-empty strings")
    return values


@functools.lru_cache(maxsize=1)
def _load_vocabulary() -> dict[str, Any]:
    import tomllib
    with ACTORS_FILE.open("rb") as handle:
        payload = tomllib.load(handle)
    authorities = payload.get("authorities")
    order = authorities.get("order") if isinstance(authorities, dict) else None
    if not isinstance(order, list) or not all(isinstance(item, str) and item for item in order):
        raise ValueError(f"{ACTORS_FILE}: [authorities] order must be a list of strings")
    return {
        "order": tuple(order),
        "actors": frozenset(_values(payload, "actors")),
        "sender_classes": frozenset(_values(payload, "sender_classes")),
        "author_kinds": frozenset(_values(payload, "author_kinds")),
        "policy_kinds": frozenset(_values(payload, "policy_kinds")),
    }


_VOCABULARY = _load_vocabulary()
AUTHORITIES_ORDER: tuple[str, ...] = tuple(_VOCABULARY["order"])
AUTHORITIES: frozenset[str] = frozenset(_VOCABULARY["order"])
ACTORS: frozenset[str] = _VOCABULARY["actors"]
SENDER_CLASSES: frozenset[str] = _VOCABULARY["sender_classes"]
AUTHOR_KINDS: frozenset[str] = _VOCABULARY["author_kinds"]
POLICY_KINDS: frozenset[str] = _VOCABULARY["policy_kinds"]

KINDS = frozenset({"steer", "ask", "answer", "ruling", "notice", "wake", "note", "relay", "batch", "reminder",
                   "offer"})
WHENS = frozenset({"now", "idle", "with_next"})
DEFAULT_WHEN: dict[str, str] = {
    "steer": "now", "ruling": "now", "notice": "now", "offer": "now", "ask": "now", "note": "with_next",
    "answer": "now", "wake": "now", "relay": "now", "batch": "now", "reminder": "now",
}
RESUME_GRANTS = frozenset({"none", "dan_follow_up"})
DISPOSITIONS = frozenset({"take", "decline"})
RECORD_ROLES = frozenset({"steer_record", "qa", "qa_pointer", "asker_pointer"})
NO_WAKE_LANDED_KINDS = frozenset({"ruling", "answer", "notice"})

_ROLE_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_AP_RE = re.compile(r"^\[ap:[A-Z0-9]{4,}\]$")
_AP_INPUT_RE = re.compile(r"^\[ap:([A-Za-z0-9]{4,})\]$", re.IGNORECASE)
_OPENCODE_FULL_RE = re.compile(r"^ses_[0-9A-Za-z]{12,}$")
_CANONICAL = ("manager, role:<name>, program:[ap:<CORE>], socket:[ap:<CORE>] or session:<full session id>")


def _normalize_ap(raw: str) -> str | None:
    found = _AP_INPUT_RE.fullmatch(raw)
    return f"[ap:{found.group(1).upper()}]" if found else None


def _full_session(sid: str) -> bool:
    if sid.startswith("cc-"):
        return bool(_UUID_RE.fullmatch(sid[3:]))
    if sid.startswith("agy-"):
        return bool(_UUID_RE.fullmatch(sid[4:]))
    return bool(_OPENCODE_FULL_RE.fullmatch(sid))


def parse_recipient(recipient: str, *, roles: Iterable[str] | None = None) -> str:
    """Return the canonical recipient address, or raise ``InvalidRecipient`` for any other form."""
    if not isinstance(recipient, str):
        raise InvalidRecipient(f"a recipient address is a non-empty string; canonical forms: {_CANONICAL}")
    text = recipient.strip()
    if not text:
        raise InvalidRecipient(f"a recipient address is a non-empty string; canonical forms: {_CANONICAL}")
    low = text.lower()
    if low == "manager":
        return "manager"
    if low.startswith("role:"):
        name = text[len("role:"):].strip()
        if not _ROLE_RE.fullmatch(name):
            raise InvalidRecipient(f"{recipient!r} is not a canonical role address; use role:<name>")
        if roles is not None and name not in roles:
            raise InvalidRecipient(f"{recipient!r} names no declared standing role")
        return f"role:{name}"
    if low.startswith("program:") or low.startswith("socket:"):
        kind = low.split(":", 1)[0]
        ap = _normalize_ap(text.split(":", 1)[1].strip())
        if ap is None:
            raise InvalidRecipient(f"{recipient!r} is not a canonical {kind} address; use {kind}:[ap:<CORE>]")
        return f"{kind}:{ap}"
    if low.startswith("session:"):
        sid = text[len("session:"):].strip()
        if not _full_session(sid):
            raise InvalidRecipient(f"{recipient!r} is not a full prefixed session id; use session:<cc-…, agy-… or ses_…>")
        return f"session:{sid}"
    hint = ""
    if roles is not None and text in roles:
        hint = f"; use role:{text}"
    elif _full_session(text):
        hint = f"; use session:{text}"
    raise InvalidRecipient(f"{recipient!r} is not a canonical recipient address (canonical forms: {_CANONICAL}){hint}")


def _closed(field: str, value: Any, allowed: frozenset[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise InvalidEnvelope(f"{field} {value!r} is not one of {', '.join(sorted(allowed))}")
    return value


def _anchor_point(field: str, value: Any) -> str:
    if not isinstance(value, str) or not _AP_RE.fullmatch(value):
        raise InvalidEnvelope(f"{field} must be an uppercase Anchor Point handle such as [ap:CORE]")
    return value


# @beacon[
#   id=msg@validate_envelope,
#   slice_labels=opc-mail,opc-allocator,
#   kind=ast,
#   comment=Validate the closed Mail envelope and normalize stored fields; reject an exact empty body only for allocator program steers, preserving existing empty-body behavior for unrelated actors, kinds and non-program notices.,
# ]
def validate_envelope(*, key: str, kind: str, sender: str, body: str, authority: str, sender_actor: str,
                      sender_class: str, author_kind: str, when: str | None = None, program: str | None = None,
                      policy_kinds: _SequenceABC = (), delegation_ap: str | None = None,
                      resume_grant: str = "none", follow_up_ap: str | None = None,
                      disposition: str | None = None, wake_landed: bool = False) -> dict[str, Any]:
    """Check the closed fields and allocator program-steer body, then return the values ``Mail.send`` stores."""
    _closed("kind", kind, KINDS)
    effective_when = DEFAULT_WHEN[kind] if when is None else when
    _closed("when", effective_when, WHENS)
    _closed("authority", authority, AUTHORITIES)
    _closed("sender_actor", sender_actor, ACTORS)
    _closed("sender_class", sender_class, SENDER_CLASSES)
    _closed("author_kind", author_kind, AUTHOR_KINDS)
    _closed("resume_grant", resume_grant, RESUME_GRANTS)
    if isinstance(policy_kinds, (str, bytes)) or not isinstance(policy_kinds, _SequenceABC):
        raise InvalidEnvelope("policy_kinds must be a sequence of PolicyKind strings")
    for item in policy_kinds:
        _closed("policy_kinds entry", item, POLICY_KINDS)
    if resume_grant == "dan_follow_up":
        if authority != "dan":
            raise InvalidEnvelope("resume_grant 'dan_follow_up' requires authority 'dan'")
        _anchor_point("follow_up_ap", follow_up_ap)
    if delegation_ap is not None:
        _anchor_point("delegation_ap", delegation_ap)
    if follow_up_ap is not None:
        _anchor_point("follow_up_ap", follow_up_ap)
    if program is not None:
        _anchor_point("program", program)
    if disposition is not None:
        _closed("disposition", disposition, DISPOSITIONS)
    if bool(wake_landed) and kind in NO_WAKE_LANDED_KINDS:
        raise InvalidEnvelope("wake_landed must be False for ruling, answer, and notice")
    if not (isinstance(sender, str) and sender):
        raise InvalidEnvelope("sender is a non-empty string")
    if not (isinstance(key, str) and key):
        raise InvalidEnvelope("key is a non-empty string")
    if not isinstance(body, str):
        raise InvalidEnvelope("body is a string")
    if body == "" and kind == "steer" and sender_actor == "allocator" and program is not None:
        raise InvalidEnvelope("allocator program steer body must not be empty")
    return {
        "kind": kind,
        "when": effective_when,
        "policy_kinds": json.dumps(list(policy_kinds), separators=(",", ":")),
        "program": program,
        "delegation_ap": delegation_ap,
        "resume_grant": resume_grant,
        "follow_up_ap": follow_up_ap,
        "disposition": disposition,
        "wake_landed": int(bool(wake_landed)),
    }
