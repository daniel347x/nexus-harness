"""Desk and Memory identity: one grammar for DR/CLM/DK/CW ids with real calendar days.

Pure standard library: no engine, Workflowy or filesystem dependency; labels, edges, claims,
the desk and the App import it. The digit suffix is unbounded (>=3), so 4+ digit counters and
six-digit UTC run stamps are never truncated.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import re
from typing import Any

MEMORY_ID_KINDS: tuple[str, ...] = ("DR", "CLM", "DK", "CW")
COUNTER_KINDS = frozenset({"DR", "CLM"})
RUN_KINDS = frozenset({"DK", "CW"})

_ID = re.compile(r"(DR|CLM|DK|CW)-(\d{8})-(\d{3,})", re.ASCII)
_FIND = re.compile(r"(?<![A-Za-z0-9])(DR|CLM|DK|CW)-(\d{8})-(\d{3,})(?![A-Za-z0-9])", re.ASCII)


@dataclass(frozen=True)
class MemoryId:
    """One parsed Desk/Memory id: kind, validated day, raw digit suffix and its integer."""

    kind: str
    day: str
    seq_str: str
    seq_int: int
    canonical: str


def _validate_day(day: str) -> None:
    """Refuse a day that is not a real calendar date (e.g. 20260230 or 20261301)."""
    try:
        datetime.strptime(day, "%Y%m%d")
    except ValueError as error:
        raise ValueError(f"not a real calendar day: {day!r}") from error


# @beacon[
#   id=memory-ids@parse_id,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Sole parser for DR/CLM/DK/CW ids: validates the kind, the real calendar day and an unbounded three-or-more digit suffix, so four-digit counters and six-digit UTC run stamps are never truncated.,
# ]
def parse_id(raw: Any, *, expected_kind: str | None = None) -> MemoryId:
    """Parse one '(DR|CLM|DK|CW)-YYYYMMDD-\\d{3,}' id; raise ``ValueError`` on any invalid part."""
    text = "" if raw is None else str(raw).strip()
    match = _ID.fullmatch(text)
    if match is None:
        raise ValueError(f"not a Desk/Memory id: {raw!r}")
    kind, day, seq = match.group(1), match.group(2), match.group(3)
    _validate_day(day)
    if expected_kind is not None and kind != expected_kind:
        raise ValueError(f"expected {expected_kind}, not {kind}: {raw!r}")
    return MemoryId(kind, day, seq, int(seq), text)


def is_valid(raw: Any, *, expected_kind: str | None = None) -> bool:
    """True when ``raw`` is one valid id (optionally of the expected kind)."""
    try:
        parse_id(raw, expected_kind=expected_kind)
    except (TypeError, ValueError):
        return False
    return True


def format_id(kind: str, day: str | date, seq: int) -> str:
    """Mint a counter id with the counter zero-padded to at least three digits."""
    if kind not in MEMORY_ID_KINDS:
        raise ValueError(f"unknown Desk/Memory kind: {kind!r}")
    if type(seq) is not int or seq < 1:
        raise ValueError(f"a counter must be an int >= 1, not {seq!r}")
    day_text = day.strftime("%Y%m%d") if isinstance(day, date) else str(day)
    _validate_day(day_text)
    return f"{kind}-{day_text}-{seq:03d}"


def format_run_id(kind: str, when: datetime) -> str:
    """Mint a UTC run id: '<kind>-YYYYMMDD-HHMMSS'; a naive datetime is refused."""
    if kind not in RUN_KINDS:
        raise ValueError(f"a run id kind is one of {sorted(RUN_KINDS)}, not {kind!r}")
    if not isinstance(when, datetime):
        raise ValueError(f"not a datetime: {when!r}")
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("format_run_id needs a timezone-aware datetime")
    utc = when.astimezone(timezone.utc)
    return f"{kind}-{utc:%Y%m%d-%H%M%S}"


def find_ids(text: str, *, kind: str | None = None) -> tuple[MemoryId, ...]:
    """Every valid id in textual order (no dedup); an optional kind narrows the scan."""
    if kind is not None and kind not in MEMORY_ID_KINDS:
        return ()
    found: list[MemoryId] = []
    for match in _FIND.finditer("" if text is None else str(text)):
        if kind is not None and match.group(1) != kind:
            continue
        day = match.group(2)
        try:
            _validate_day(day)
        except ValueError:
            continue
        seq = match.group(3)
        found.append(MemoryId(match.group(1), day, seq, int(seq), match.group(0)))
    return tuple(found)


def grammar_descriptor() -> dict[str, Any]:
    """The machine-readable Desk/Memory grammar, JSON-serializable for the App's metadata route."""
    return {
        "schema_version": 1,
        "kinds": list(MEMORY_ID_KINDS),
        "counter_kinds": sorted(COUNTER_KINDS),
        "run_kinds": sorted(RUN_KINDS),
        "pattern": r"(DR|CLM|DK|CW)-\d{8}-\d{3,}",
        "day_pattern": r"\d{8}",
        "min_seq_digits": 3,
        "run_id_format": "%Y%m%d-%H%M%S",
        "run_id_timezone": "UTC",
    }
