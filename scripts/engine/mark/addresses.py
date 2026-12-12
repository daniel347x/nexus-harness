"""Canonical mark addresses and the bidirectional wire-key codec; no bare UUID is ever admitted on a live path."""
from __future__ import annotations

import hashlib
import re

from session_ids import backend_of as session_backend_of, parse_session_id

from ..seats.address import AddressKind, parse_address
from ..store import StoreError


class MarkError(StoreError):
    """Base domain error for mark work."""


class MarkMigrationPendingError(MarkError):
    """The one-time mark migration has not run; every live path fails closed until it has."""


class MarkConflictError(MarkError):
    """The caller's observed version is stale; nothing was written."""

    def __init__(self, message: str, *, expected: int | None = None, actual: int | None = None):
        super().__init__(message)
        self.expected = expected
        self.actual = actual


class MarkAddressError(MarkError, ValueError):
    """A malformed subject or address, or a bare UUID on a live path."""


class MarkNotFoundError(MarkError, LookupError):
    """A mutation whose target must already exist (keep never invents a star)."""


class MarkParityError(MarkError):
    """A legacy source did not verify, or could not be parsed."""


PROGRAM_CORE_RE = r"[A-Z0-9]{3,16}"
MODEL_RE = r"[^\s\x00-\x1f\x7f-\x9f/]+/[^\s\x00-\x1f\x7f-\x9f]+"

_PROGRAM = re.compile(rf"^program:\[ap:({PROGRAM_CORE_RE})\]$")
_MODEL = re.compile(rf"^model:({MODEL_RE})$")
_SUBJECT_KINDS = (AddressKind.PROGRAM, AddressKind.SESSION, AddressKind.TURN, AddressKind.VIEW)

_NOTE_SUBJECT_PREFIX = {"turn": "turn:", "session": "session:", "view_saved": "view:",
                        "view_recent": "view:", "program": "program:"}


def _refuse(subject) -> MarkAddressError:
    return MarkAddressError(f"not a canonical mark subject (bare UUIDs are ambiguous): {subject!r}")


def backend_of_sid(sid: str) -> str:
    """The one backend a prefixed session id names: cc- → claude, agy- → antigravity, ses_ → opencode."""
    try:
        return session_backend_of(sid)
    except (TypeError, ValueError):
        raise _refuse(sid) from None


def validate_subject(subject: str) -> str:
    """Admit exactly program:[ap:CORE], session:<prefixed sid>, turn:<prefixed sid>@<msg>[/<call>],
    view:<view_id> or model:<provider>/<model>; anything else (a bare UUID included) is refused."""
    if isinstance(subject, str):
        if _MODEL.fullmatch(subject):
            return subject
        try:
            parsed = parse_address(subject, allowed_kinds=_SUBJECT_KINDS, min_opencode_len=4)
        except ValueError:
            raise _refuse(subject) from None
        if parsed.kind is AddressKind.PROGRAM and _PROGRAM.fullmatch(parsed.canonical) is None:
            raise _refuse(subject)
        return parsed.canonical
    raise _refuse(subject)


def subject_for_note(subject_kind: str, subject_id: str) -> str:
    """The canonical subject a note of this kind and id lives under."""
    prefix = _NOTE_SUBJECT_PREFIX.get(subject_kind) if isinstance(subject_kind, str) else None
    if prefix is None:
        raise MarkAddressError(f"not a note subject kind: {subject_kind!r}")
    if not isinstance(subject_id, str) or not subject_id:
        raise MarkAddressError(f"a note subject id is a non-empty string: {subject_id!r}")
    return validate_subject(prefix + subject_id)


def to_canonical(wire_key: str) -> str:
    """The canonical subject for one wire key (program:CORE, session:backend:sid, item:backend:sid@msg[/call],
    view:view_id, model:provider/model); any other shape is refused."""
    if not isinstance(wire_key, str):
        raise _refuse(wire_key)
    if wire_key.startswith("program:"):
        core = wire_key[len("program:"):]
        if not re.fullmatch(PROGRAM_CORE_RE, core):
            raise _refuse(wire_key)
        return f"program:[ap:{core}]"
    if wire_key.startswith("session:"):
        backend, sep, sid = wire_key[len("session:"):].partition(":")
        if not sep or backend != backend_of_sid(sid):
            raise _refuse(wire_key)
        return validate_subject("session:" + sid)
    if wire_key.startswith("item:"):
        backend, sep, item = wire_key[len("item:"):].partition(":")
        sid, at, tail = item.partition("@")
        if not sep or not at or not sid or not tail or backend != backend_of_sid(sid):
            raise _refuse(wire_key)
        return validate_subject(f"turn:{sid}@{tail}")
    if wire_key.startswith("view:"):
        return validate_subject(wire_key)
    if wire_key.startswith("model:"):
        return validate_subject(wire_key)
    raise _refuse(wire_key)


def to_wire(subject: str) -> str:
    """The wire key for one canonical subject; the exact inverse of to_canonical.

    Canonical parsing is the one logical-address codec's (``address.parse_address``), so a session or turn the
    admission path accepts (any token the session codec admits) always has a wire spelling; ``model:`` stays this
    layer's own subject, and the 16-character program-core ceiling is preserved for the wire's bare core form."""
    if isinstance(subject, str) and _MODEL.fullmatch(subject):
        return subject
    try:
        parsed = parse_address(subject, allowed_kinds=_SUBJECT_KINDS, min_opencode_len=4)
    except ValueError:
        raise _refuse(subject) from None
    if parsed.kind is AddressKind.PROGRAM:
        match = _PROGRAM.fullmatch(parsed.canonical)
        if match is None:
            raise _refuse(subject)
        return f"program:{match.group(1)}"
    if parsed.kind is AddressKind.SESSION:
        return f"session:{parsed.session_ref.backend}:{parsed.session_ref.canonical_id}"
    if parsed.kind is AddressKind.TURN:
        return f"item:{parsed.session_ref.backend}:{parsed.value}"
    if parsed.kind is AddressKind.VIEW:
        return parsed.canonical
    raise _refuse(subject)


def round_reads_range(prefixed_sid: str) -> tuple[str, str]:
    """The half-open turn-subject range one session's round reads scan (ord('@') == 64, ord('A') == 65).

    The session id is validated and canonicalized by the one session codec, so an id the mark admission path accepts
    never has a second, narrower grammar here."""
    try:
        sid = parse_session_id(prefixed_sid, min_opencode_len=4).canonical_id
    except (TypeError, ValueError):
        raise _refuse(prefixed_sid) from None
    return f"turn:{sid}@", f"turn:{sid}A"


def parse_legacy_view_key(raw_key: str) -> tuple[str, str]:
    """One legacy view key as (root_kind, root_ref); used only by the importer (binding A1: the trail card
    never decides root_kind). Strip at most one leading ``view:`` before parsing."""
    if not isinstance(raw_key, str):
        raise MarkParityError(f"unparseable legacy view key: {raw_key!r}")
    text = raw_key[5:] if raw_key.startswith("view:") else raw_key
    if text.startswith("view:"):
        raise MarkParityError(f"unparseable legacy view key: {raw_key!r}")
    match = re.fullmatch(r"(node|subtree|dock):ap:([A-Za-z0-9]{3,16})", text)
    if match:
        return match.group(1), f"[ap:{match.group(2).upper()}]"
    match = re.fullmatch(r"(node|subtree|dock):hex:([0-9a-fA-F]{8})", text)
    if match:
        return match.group(1), match.group(2).lower()
    match = re.fullmatch(r"pick:(dock|group|parcel|estate):([0-9a-zA-Z_-]{1,64})", text)
    if match:
        return match.group(1), f"pick:{match.group(1)}:{match.group(2)}"
    raise MarkParityError(f"unparseable legacy view key: {raw_key!r}")


def legacy_view_id(root_kind: str, root_ref: str) -> str:
    """The deterministic opaque view id one legacy (root_kind, root_ref) imports as."""
    digest = hashlib.sha256(f"{root_kind}:{root_ref}".encode("utf-8")).hexdigest()[:16]
    return "vw_" + digest
