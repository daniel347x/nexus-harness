"""Closed, stdlib-only typed records for the allocator's step-4 SQLite authority.

Nothing here touches SQLite, Workflowy or the engine store: these are the whole-row codecs shared by
kept allocator writers and readers. Bounded JSON documents are carried as Python values and encoded
whole by ``to_row`` (preserving SQL NULL for ``None``).
"""
from __future__ import annotations

from dataclasses import dataclass, fields
import json
import math
from typing import Any, ClassVar, Mapping


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


CAP_KINDS = ("fraction_of_limit", "absolute")


# @beacon[
#   id=engine-alloc@Cap,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Turns "80%" text, a mapping or a number into one frozen cap value once at the CLI boundary and computes its window limit; a negative, non-finite or unknown cap fails closed with ValueError.,
# ]
@dataclass(frozen=True)
class Cap:
    """One cap: a share of the window limit or an absolute amount."""

    kind: str
    value: float
    unit: str

    def __post_init__(self):
        if self.kind not in CAP_KINDS:
            raise ValueError(f"unknown cap kind: {self.kind!r}")
        object.__setattr__(self, "value", _finite(self.value, "cap value"))
        if self.value < 0:
            raise ValueError("cap value must be nonnegative")
        if not isinstance(self.unit, str) or not self.unit.strip():
            raise ValueError("cap unit must be non-empty text")


def parse_cap(raw) -> Cap:
    """Normalize a typed cap, ``{kind, value, unit}`` mapping, percentage text or a number into a ``Cap``."""
    if isinstance(raw, Cap):
        return raw
    if isinstance(raw, Mapping):
        try:
            return Cap(raw["kind"], raw["value"], raw["unit"])
        except KeyError as missing:
            raise ValueError(f"cap mapping is missing {missing.args[0]}") from None
    if isinstance(raw, str):
        text = raw.strip()
        if not text.endswith("%"):
            raise ValueError(f"cap text must be a percentage (e.g. '80%'), not {raw!r}")
        try:
            percent = float(text[:-1])
        except ValueError:
            raise ValueError(f"cap text must be a percentage (e.g. '80%'), not {raw!r}") from None
        return Cap("fraction_of_limit", percent / 100.0, "fraction")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"cap must be a Cap, a mapping, a percentage or a number, not {type(raw).__name__}")
    return Cap("absolute", _finite(raw, "cap value"), "points")


def cap_limit_amount(cap: Cap, window_limit: float) -> float:
    """The amount a cap allows inside one window: a share of the limit, or the absolute value."""
    if cap.kind == "fraction_of_limit":
        return cap.value * _finite(window_limit, "window limit")
    return cap.value


# @beacon[
#   id=engine-alloc@Lookback,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=One frozen lookback in seconds parsed once from 'h'/'d' text at the CLI boundary and formatted back for display; zero or negative lookbacks fail closed.,
# ]
@dataclass(frozen=True)
class Lookback:
    """One positive lookback window, in seconds."""

    duration_seconds: int

    def __post_init__(self):
        if isinstance(self.duration_seconds, bool) or not isinstance(self.duration_seconds, int):
            raise ValueError("lookback must be whole seconds")
        if self.duration_seconds <= 0:
            raise ValueError("lookback must be positive")


STANDARD_LOOKBACKS = (Lookback(3600), Lookback(21600), Lookback(86400))

_LOOKBACK_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_lookback(raw) -> Lookback:
    """Normalize a ``Lookback``, whole seconds or ``1h``/``30m``/``2d`` text into a ``Lookback``."""
    if isinstance(raw, Lookback):
        return raw
    if isinstance(raw, bool):
        raise ValueError("lookback must be a duration")
    if isinstance(raw, int):
        return Lookback(raw)
    if isinstance(raw, float) and raw.is_integer():
        return Lookback(int(raw))
    if isinstance(raw, str):
        text = raw.strip().lower()
        unit = text[-1:] if text else ""
        if unit in _LOOKBACK_UNITS:
            try:
                amount = int(text[:-1])
            except ValueError:
                raise ValueError(f"lookback text must look like '6h' or '2d', not {raw!r}") from None
            return Lookback(amount * _LOOKBACK_UNITS[unit])
    raise ValueError(f"lookback must be a Lookback, whole seconds or '<n>h', not {raw!r}")


def format_lookback(lb: Lookback) -> str:
    """Render a lookback: days, hours, minutes or seconds, whichever is exact."""
    if lb.duration_seconds % 86400 == 0:
        return f"{lb.duration_seconds // 86400}d"
    if lb.duration_seconds % 3600 == 0:
        return f"{lb.duration_seconds // 3600}h"
    if lb.duration_seconds % 60 == 0:
        return f"{lb.duration_seconds // 60}m"
    return f"{lb.duration_seconds}s"


class _Record:
    """Row codec shared by kept entity records: ``to_row`` writes columns, ``from_row`` reads them back."""

    _COLUMN_MAP: ClassVar[dict] = {}
    _JSON_COLUMNS: ClassVar[tuple] = ()

    def to_row(self) -> dict:
        row = {}
        for item in fields(self):
            column = self._COLUMN_MAP.get(item.name, item.name)
            value = getattr(self, item.name)
            row[column] = None if value is None else (_dump(value) if column in self._JSON_COLUMNS else value)
        return row

    @classmethod
    def from_row(cls, row: Mapping[str, Any]):
        data = {}
        for item in fields(cls):
            column = cls._COLUMN_MAP.get(item.name, item.name)
            if column not in row:
                continue
            value = row[column]
            data[item.name] = json.loads(value) if column in cls._JSON_COLUMNS and isinstance(value, str) else value
        return cls(**data)


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


@dataclass(frozen=True)
class QueueEntry(_Record):
    """One program's step-4 queue row."""

    queue_key: str
    queue_class: str
    care: str
    state: str
    program: str | None = None
    words: str = ""
    note: str = ""
    unlined: int = 0
    lines_min: int | None = None
    lines_max: int | None = None
    lines_fixed: int | None = None
    demand_lines: int | None = None
    share: float | None = None
    audit_level: str | None = None
    audit_final: int = 0
    cap_pool: str | None = None
    cap_kind: str | None = None
    cap_value: float | None = None
    cap_unit: str | None = None
    start_cmd: tuple = ()
    sort_order: int = 0
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""

    _COLUMN_MAP: ClassVar[dict] = {"queue_class": "class", "start_cmd": "start_cmd_json"}
    _JSON_COLUMNS: ClassVar[tuple] = ("start_cmd_json",)


@dataclass(frozen=True)
class HoldRecord(_Record):
    """One program hold and its release rule (step 4: owner_seat + created_by)."""

    hold_id: str
    queue_key: str
    state: str
    owner_seat: str
    created_by: str
    held_at: float
    release_kind: str
    program: str | None = None
    release_at: float | None = None
    reason_text: str = ""
    released_at: float | None = None
    released_by: str | None = None
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""


@dataclass(frozen=True)
class SpikeRecord(_Record):
    """One planned heavy-spend spike (step 4: paired started_at/started_by)."""

    spike_id: str
    label: str
    starts_at: float
    release_by: float
    pace: float
    state: str
    started_at: float | None = None
    started_by: str | None = None
    cancelled_at: float | None = None
    cancelled_by: str | None = None
    note: str = ""
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""


@dataclass(frozen=True)
class LadderRecord(_Record):
    """One caller-scoped ladder header (step 4)."""

    ladder_id: str
    scope_kind: str
    scope_key: str
    ladder_name: str
    roles: tuple
    enabled: int
    pinned: int
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""

    _COLUMN_MAP: ClassVar[dict] = {"roles": "roles_json"}
    _JSON_COLUMNS: ClassVar[tuple] = ("roles_json",)


@dataclass(frozen=True)
class LadderRung(_Record):
    """One ordered rung of a ladder (step 4: preferred | acceptable | last_resort)."""

    ladder_id: str
    tier: str
    ordinal: int
    agent: str
    model: str = ""
    effort: str = ""
    account: str = ""
    route_pool: str = ""
    banned: int = 0


@dataclass(frozen=True)
class DirectiveRecord(_Record):
    """One immutable step-4 directive revision with its explicit presence flags."""

    directive_id: str = ""
    directive_version: int = 1
    payload_sha256: str = ""
    program: str = ""
    verb: str = "run"
    disposition: str = "effective"
    supersedes_directive_id: str | None = None
    message_id: str = ""
    has_lines: int = 0
    lines: int | None = None
    lines_held_by_dan: int = 0
    has_audit_level: int = 0
    audit_level: str | None = None
    has_seats: int = 0
    has_closed_families: int = 0
    closed_families: tuple | None = None
    has_wait: int = 0
    wait_until: float | None = None
    wait_reason: str = ""
    wait_account: str = ""
    why: str = ""
    has_line_summary: int = 0
    line_summary: str | None = None
    has_message_body: int = 0
    message_body: str | None = None
    created_at: float = 0.0
    created_by: str = ""

    _COLUMN_MAP: ClassVar[dict] = {"closed_families": "closed_families_json"}
    _JSON_COLUMNS: ClassVar[tuple] = ("closed_families_json",)


@dataclass(frozen=True)
class DirectiveSeat(_Record):
    """One normalized role/ladder seat rung of a directive."""

    directive_id: str = ""
    role_or_ladder: str = ""
    rank_order: int = 0
    agent: str = ""
    account: str = ""
    slot_count: int = 1


@dataclass(frozen=True)
class GlobalClosuresRecord(_Record):
    """Singleton global pool closures row (alloc_global_closures)."""

    id: int = 1
    closed_families: tuple | None = None
    version: int = 1
    updated_by: str = ""
    updated_at: float = 0.0

    _JSON_COLUMNS: ClassVar[tuple] = ("closed_families",)


@dataclass(frozen=True)
class SessionBackgroundRecord(_Record):
    """Session background classification row (alloc_session_background)."""

    session_id: str = ""
    classification: str = "not_recorded"
