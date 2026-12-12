"""Canonical Manager-Session identity: one spelling for a frozen, orderable logical id.

Pure standard library: no engine, Workflowy or filesystem dependency. Live identity belongs to
the seats tenures; ``import_historical_title`` exists only for the one-time import of archived
titles.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

_STRICT = re.compile(r"Manager-Session-(\d{3,})(?:-([a-z]))?", re.ASCII)
_BARE = re.compile(r"(\d+)(?:[.\-]?([A-Za-z]))?", re.ASCII)
_LEADING = re.compile(
    r"\s*(?:\[ap:[A-Za-z0-9]{3,}\]\s+)?Manager-Session-(\d{3,})(?:-([a-z]))?(?![A-Za-z0-9-])",
    re.ASCII,
)
_HISTORICAL = re.compile(r"Manager-Session-(\d{3,})(?:-([a-z]))?(?![A-Za-z0-9-])", re.ASCII)
_SUB = re.compile(r"[a-z]", re.ASCII)


@dataclass(frozen=True, order=True)
class ManagerSessionId:
    """One logical Manager Session: ordinal >= 1 plus an optional single-letter sub-ordinal."""

    ordinal: int
    sub_ordinal: str = ""

    def __post_init__(self) -> None:
        if type(self.ordinal) is not int or self.ordinal < 1:
            raise ValueError(f"a Manager-Session ordinal must be an int >= 1, not {self.ordinal!r}")
        if self.sub_ordinal != "" and _SUB.fullmatch(self.sub_ordinal) is None:
            raise ValueError(f"a Manager-Session sub-ordinal is '' or one [a-z], not {self.sub_ordinal!r}")


def format_short_stamp(msid: ManagerSessionId) -> str:
    """Return 'NNN' or 'NNN-x' (the canonical CLI stamp)."""
    if not isinstance(msid, ManagerSessionId):
        raise ValueError(f"not a ManagerSessionId: {msid!r}")
    return f"{msid.ordinal:03d}" + (f"-{msid.sub_ordinal}" if msid.sub_ordinal else "")


def format_manager_session(msid: ManagerSessionId | int, sub_ordinal: str = "") -> str:
    """Return 'Manager-Session-NNN' or 'Manager-Session-NNN-x' (0-padded to at least 3 digits)."""
    if isinstance(msid, ManagerSessionId):
        if sub_ordinal:
            raise ValueError("pass a ManagerSessionId or an ordinal with a sub-ordinal, not both")
        value = msid
    elif type(msid) is int:
        value = ManagerSessionId(msid, sub_ordinal)
    else:
        raise ValueError(f"not a ManagerSessionId or ordinal: {msid!r}")
    return f"Manager-Session-{format_short_stamp(value)}"


# @beacon[
#   id=manager-session-ids@parse_manager_session,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Sole parser for Manager-Session-NNN[-x] and, when explicitly allowed, the legacy CLI stamps 84, 084-b, 84b and 084.B; the ordinal is >= 1 and the sub-ordinal one lowercase ASCII letter.,
# ]
def parse_manager_session(raw: Any, *, allow_bare: bool = False) -> ManagerSessionId:
    """Parse 'Manager-Session-NNN[-x]'; with allow_bare, also legacy stamps like '84b' or '084.B'."""
    text = "" if raw is None else str(raw).strip()
    match = _STRICT.fullmatch(text)
    if match is not None:
        return ManagerSessionId(int(match.group(1)), match.group(2) or "")
    if allow_bare:
        match = _BARE.fullmatch(text)
        if match is not None:
            return ManagerSessionId(int(match.group(1)), (match.group(2) or "").lower())
    raise ValueError(f"not a Manager-Session id: {raw!r}")


def extract_from_dock_name(name: Any) -> ManagerSessionId | None:
    """Parse the leading '(?:[ap:CORE] )?Manager-Session-NNN[-x]' of a Dock title, or None."""
    text = "" if name is None else str(name)
    match = _LEADING.match(text)
    if match is None:
        return None
    try:
        return ManagerSessionId(int(match.group(1)), match.group(2) or "")
    except ValueError:
        return None


def import_historical_title(text: Any) -> ManagerSessionId | None:
    """One-time historical import: the first valid Manager-Session-NNN[-x] anywhere, or None."""
    for match in _HISTORICAL.finditer("" if text is None else str(text)):
        try:
            return ManagerSessionId(int(match.group(1)), match.group(2) or "")
        except ValueError:
            continue
    return None


# @beacon[
#   id=manager-session-ids@find_manager_sessions,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Every valid Manager-Session-NNN[-x] mention anywhere in text, in textual order and canonicalized, so a mention reader never keeps a second Manager-Session grammar.,
# ]
def find_manager_sessions(text: Any) -> tuple[str, ...]:
    """Every valid Manager-Session-NNN[-x] mention anywhere in ``text``, in textual order, canonicalized.

    The scan lives in this codec so a mention reader (memory edges) never keeps a second Manager-Session grammar.
    """
    found: list[str] = []
    for match in _HISTORICAL.finditer("" if text is None else str(text)):
        try:
            found.append(format_manager_session(ManagerSessionId(int(match.group(1)), match.group(2) or "")))
        except ValueError:
            continue
    return tuple(found)


def grammar_descriptor() -> dict[str, Any]:
    """The machine-readable Manager-Session grammar, JSON-serializable for the App's metadata route."""
    return {
        "schema_version": 1,
        "ordinal_pattern": r"\d{3,}",
        "sub_ordinal_pattern": r"[a-z]",
        "canonical_pattern": r"Manager-Session-\d{3,}(?:-[a-z])?",
        "bare_pattern": r"\d+(?:[.-]?[a-z])?",
        "min_ordinal": 1,
        "historical_import": True,
    }
