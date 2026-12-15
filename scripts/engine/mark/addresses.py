"""Canonical mark addresses and the bidirectional wire-key codec; pure syntax only, zero bare UUIDs."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
import re
from typing import Any

from anchor_ids import try_parse_handle
from session_ids import parse_session_id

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


ENGINES: tuple[str, ...] = ("claude", "antigravity", "opencode")

PROGRAM_CORE_RE = r"[A-Z0-9]{3,16}"
MODEL_RE = r"[^\s\x00-\x1f\x7f-\x9f/]+/[^\s\x00-\x1f\x7f-\x9f]+"
VIEW_ID_RE = re.compile(r"^vw_[0-9a-f]{8,37}$")

_PROGRAM_CORE = re.compile(rf"^{PROGRAM_CORE_RE}$")
_MODEL_VALUE = re.compile(rf"^{MODEL_RE}$")
_PART_RE = re.compile(r"[A-Za-z0-9_-]{1,256}", re.ASCII)

_NOTE_SUBJECT_PREFIX = {
    "turn": "turn:",
    "session": "session:",
    "view_saved": "view:",
    "view_recent": "view:",
    "program": "program:",
}


class MarkAddressKind(str, Enum):
    """Closed syntax kinds for canonical mark addresses."""

    PROGRAM = "program"
    SESSION = "session"
    TURN = "turn"
    VIEW = "view"
    MODEL = "model"


@dataclass(frozen=True)
class MarkAddress:
    """One syntax-validated canonical mark address (no engine derived from any id prefix)."""

    kind: MarkAddressKind
    canonical: str
    value: str
    session_id: str | None = None
    message_id: str | None = None
    call_id: str | None = None


def _refuse(subject: Any) -> MarkAddressError:
    return MarkAddressError(f"not a canonical mark subject (bare UUIDs are ambiguous): {subject!r}")


# @beacon[
#   id=engine-mark@parse_mark_address,
#   slice_labels=opc-marks,opc-addressing,
#   kind=ast,
#   comment=Syntax-only parser for the five canonical mark address kinds (program, session, turn, view, model) using anchor_ids.try_parse_handle and session_ids.parse_session_id with zero prefix-to-engine derivation.,
# ]
def parse_mark_address(
    raw: Any,
    *,
    allowed_kinds: Iterable[MarkAddressKind] | None = None,
    min_opencode_len: int = 4,
) -> MarkAddress:
    """Parse one canonical mark address strictly by syntax; bare UUIDs and unknown shapes are refused."""
    if not isinstance(raw, str) or not raw or ":" not in raw:
        raise _refuse(raw)
    prefix, _, value = raw.partition(":")
    if prefix == "program":
        if not (value.lower().startswith("[ap:") and value.endswith("]")):
            raise _refuse(raw)
        handle = try_parse_handle(value)
        if handle is None or handle.kind != "ap" or _PROGRAM_CORE.fullmatch(handle.core_or_hex) is None:
            raise _refuse(raw)
        parsed = MarkAddress(MarkAddressKind.PROGRAM, f"program:{handle.canonical}", handle.canonical)
    elif prefix == "session":
        try:
            sid = parse_session_id(value, min_opencode_len=min_opencode_len).canonical_id
        except (TypeError, ValueError):
            raise _refuse(raw) from None
        parsed = MarkAddress(MarkAddressKind.SESSION, f"session:{sid}", sid, session_id=sid)
    elif prefix == "turn":
        sid_raw, at, tail = value.partition("@")
        if not at or not sid_raw or not tail:
            raise _refuse(raw)
        message, slash, call = tail.partition("/")
        if _PART_RE.fullmatch(message) is None or (slash and _PART_RE.fullmatch(call) is None):
            raise _refuse(raw)
        try:
            sid = parse_session_id(sid_raw, min_opencode_len=min_opencode_len).canonical_id
        except (TypeError, ValueError):
            raise _refuse(raw) from None
        body = f"{sid}@{message}" + (f"/{call}" if slash else "")
        parsed = MarkAddress(
            MarkAddressKind.TURN,
            f"turn:{body}",
            body,
            session_id=sid,
            message_id=message,
            call_id=call or None,
        )
    elif prefix == "view":
        if VIEW_ID_RE.fullmatch(value) is None:
            raise _refuse(raw)
        parsed = MarkAddress(MarkAddressKind.VIEW, f"view:{value}", value)
    elif prefix == "model":
        if _MODEL_VALUE.fullmatch(value) is None:
            raise _refuse(raw)
        parsed = MarkAddress(MarkAddressKind.MODEL, f"model:{value}", value)
    else:
        raise _refuse(raw)

    if allowed_kinds is not None:
        allowed: set[MarkAddressKind] = set()
        for item in allowed_kinds:
            if isinstance(item, MarkAddressKind):
                allowed.add(item)
            else:
                try:
                    allowed.add(MarkAddressKind(item))
                except ValueError:
                    raise MarkAddressError(f"unknown mark address kind: {item!r}") from None
        if parsed.kind not in allowed:
            raise _refuse(raw)
    return parsed


def validate_subject(subject: str) -> str:
    """Admit exactly program:[ap:CORE], session:<prefixed sid>, turn:<prefixed sid>@<msg>[/<call>],
    view:<view_id> or model:<provider>/<model>; anything else (a bare UUID included) is refused."""
    return parse_mark_address(subject).canonical


def subject_for_note(subject_kind: str, subject_id: str) -> str:
    """The canonical subject a note of this kind and id lives under."""
    prefix = _NOTE_SUBJECT_PREFIX.get(subject_kind) if isinstance(subject_kind, str) else None
    if prefix is None:
        raise MarkAddressError(f"not a note subject kind: {subject_kind!r}")
    if not isinstance(subject_id, str) or not subject_id:
        raise MarkAddressError(f"a note subject id is a non-empty string: {subject_id!r}")
    return validate_subject(prefix + subject_id)


def to_canonical(wire_key: str) -> str:
    """The canonical subject for one wire key (program:CORE, session:[engine:]sid, item:[engine:]sid@msg[/call],
    view:view_id, model:provider/model); any legacy engine token is validated strictly against ENGINES."""
    if not isinstance(wire_key, str):
        raise _refuse(wire_key)
    if wire_key.startswith("program:"):
        core = wire_key[len("program:"):]
        if _PROGRAM_CORE.fullmatch(core) is None:
            raise _refuse(wire_key)
        return f"program:[ap:{core}]"
    if wire_key.startswith("session:"):
        rest = wire_key[len("session:"):]
        if ":" in rest:
            engine_tok, _, sid = rest.partition(":")
            if engine_tok not in ENGINES or not sid:
                raise _refuse(wire_key)
            return validate_subject("session:" + sid)
        return validate_subject("session:" + rest)
    if wire_key.startswith("item:"):
        rest = wire_key[len("item:"):]
        head, at, tail = rest.partition("@")
        if not at or not head or not tail:
            raise _refuse(wire_key)
        if ":" in head:
            engine_tok, _, sid = head.partition(":")
            if engine_tok not in ENGINES or not sid:
                raise _refuse(wire_key)
        else:
            sid = head
        return validate_subject(f"turn:{sid}@{tail}")
    if wire_key.startswith("view:") or wire_key.startswith("model:"):
        return validate_subject(wire_key)
    raise _refuse(wire_key)


def to_wire(subject: str, *, engine: str | None = None) -> str:
    """The wire key for one canonical subject; emits engine-free session/item keys unless an explicit
    engine in ENGINES is passed by the caller (never inferred from a session id prefix)."""
    parsed = parse_mark_address(subject)
    if engine is not None:
        if not isinstance(engine, str) or engine not in ENGINES:
            raise MarkAddressError(f"unknown mark wire engine: {engine!r}")
        if parsed.kind not in (MarkAddressKind.SESSION, MarkAddressKind.TURN):
            raise MarkAddressError(f"engine is only valid for session or turn subjects, not {parsed.kind.value!r}")
    if parsed.kind is MarkAddressKind.PROGRAM:
        return f"program:{parsed.value[4:-1]}"
    if parsed.kind is MarkAddressKind.SESSION:
        return f"session:{engine}:{parsed.value}" if engine is not None else f"session:{parsed.value}"
    if parsed.kind is MarkAddressKind.TURN:
        return f"item:{engine}:{parsed.value}" if engine is not None else f"item:{parsed.value}"
    return parsed.canonical


def round_reads_range(prefixed_sid: str) -> tuple[str, str]:
    """The half-open turn-subject range one session's round reads scan (ord('@') == 64, ord('A') == 65)."""
    if not isinstance(prefixed_sid, str):
        raise _refuse(prefixed_sid)
    try:
        sid = parse_session_id(prefixed_sid, min_opencode_len=4).canonical_id
    except (TypeError, ValueError):
        raise _refuse(prefixed_sid) from None
    return f"turn:{sid}@", f"turn:{sid}A"
