"""Closed, stdlib-only typed records for the allocator's SQLite authority.

Nothing here touches SQLite, Workflowy or the engine store: these are the whole-row codecs every allocator writer and
the read-only Room queries share, so a cap, a lookback or a solver reference kind can never round-trip as a loose
string. Bounded JSON documents are carried as Python values and encoded whole by ``to_row``.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from enum import Enum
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


# @beacon[
#   id=engine-alloc@VariableRefKind,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=The closed set of solver variable kinds; VariableRef rejects a raw string so a plan row can never be matched by its human debug label.,
# ]
class VariableRefKind(str, Enum):
    """Every solver variable the allocator plan may bind; a raw string is never a kind."""

    ACTIVE = "active"
    LINES = "lines"
    LINE_CHANGE = "line_change"
    PRIMARY_PRESENCE = "primary_presence"
    SEAT_CHOICE = "seat_choice"
    SEAT_CHANGE = "seat_change"
    START_SLOT = "start_slot"
    WORK = "work"
    ROUTE_FLOW = "route_flow"
    CHATGPT_SELECTOR = "chatgpt_selector"
    OCCUPIED_SUPPORT = "occupied_support"
    NEW_CAPPED_SEATS = "new_capped_seats"
    CHATGPT_FUNDING = "chatgpt_funding"
    ROOM_ROUNDING_SLACK = "room_rounding_slack"


# @beacon[
#   id=engine-alloc@ConstraintRefKind,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=The closed set of solver constraint kinds; ConstraintRef rejects a raw string so a plan row can never be matched by its human debug label.,
# ]
class ConstraintRefKind(str, Enum):
    """Every solver constraint the allocator plan may enforce; human row labels are never inspected."""

    RULE_LINES_FLOOR = "rule_lines_floor"
    ONE_SEAT_PER_BLOCK = "one_seat_per_block"
    DECIDING_OFF_MAKERS = "deciding_off_makers"
    LINE_INCREASE = "line_increase"
    LINE_DECREASE = "line_decrease"
    SEAT_INCREASE = "seat_increase"
    SEAT_DECREASE = "seat_decrease"
    WORK_CAPACITY = "work_capacity"
    ROUTE_BALANCE = "route_balance"
    FINITE_BACKLOG = "finite_backlog"
    REMAINING_SEAT_CAP = "remaining_seat_cap"
    ROLLING_MEAN = "rolling_mean"
    ROLLING_P90 = "rolling_p90"
    FIRST_USE_MEAN = "first_use_mean"
    FIRST_USE_P90 = "first_use_p90"
    PACED_MEAN = "paced_mean"
    BUCKET_MEAN = "bucket_mean"
    CHATGPT_PHYSICAL_MEAN = "chatgpt_physical_mean"
    CHATGPT_PHYSICAL_P90 = "chatgpt_physical_p90"
    HARD_P90 = "hard_p90"
    DATED_MEAN_LIMIT = "dated_mean_limit"
    ONE_LOOK_ROOM = "one_look_room"
    PROGRAM_CAP = "program_cap"
    CHATGPT_FLEET_BALANCE = "chatgpt_fleet_balance"
    CHATGPT_FLEET_ROOM = "chatgpt_fleet_room"
    CHATGPT_FLEET_BUCKET = "chatgpt_fleet_bucket"
    CANONICAL_WAIT = "canonical_wait"


CAP_KINDS = ("fraction_of_limit", "absolute")


# @beacon[
#   id=engine-alloc@Cap,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Turns "80%" text, a mapping or a number into one frozen cap value once, at the CLI/import boundary, and computes its window limit for solver use; a negative, non-finite or unknown cap fails closed with ValueError.,
# ]
@dataclass(frozen=True)
class Cap:
    """One solver cap: a share of the window limit or an absolute amount."""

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
    """Normalize a typed cap, ``{kind, value, unit}`` mapping, legacy percentage text or a number into a ``Cap``."""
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
#   comment=One frozen lookback in seconds parsed once from 'h'/'d' text at the CLI/import boundary and formatted back for display; zero or negative lookbacks fail closed.,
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
    """Render a lookback for the cockpit: days, hours, minutes or seconds, whichever is exact."""
    if lb.duration_seconds % 86400 == 0:
        return f"{lb.duration_seconds // 86400}d"
    if lb.duration_seconds % 3600 == 0:
        return f"{lb.duration_seconds // 3600}h"
    if lb.duration_seconds % 60 == 0:
        return f"{lb.duration_seconds // 60}m"
    return f"{lb.duration_seconds}s"


def _ref_kind(value, enum):
    if isinstance(value, enum):
        return value
    try:
        return enum(value)
    except (ValueError, TypeError):
        raise TypeError(f"{value!r} is not a {enum.__name__}") from None


@dataclass(frozen=True)
class VariableRef:
    """One solver variable: a closed kind plus the coordinates the plan binds it under."""

    kind: VariableRefKind
    name: str = ""
    column: str = ""
    role: str = ""
    program: str = ""
    window: str = ""

    def __post_init__(self):
        object.__setattr__(self, "kind", _ref_kind(self.kind, VariableRefKind))


@dataclass(frozen=True)
class ConstraintRef:
    """One solver constraint: a closed kind plus the coordinates it was built for."""

    kind: ConstraintRefKind
    name: str = ""
    row: str = ""
    program: str = ""
    window: str = ""

    def __post_init__(self):
        object.__setattr__(self, "kind", _ref_kind(self.kind, ConstraintRefKind))


class _Record:
    """Row codec shared by the entity records: ``to_row`` writes columns, ``from_row`` reads them back."""

    _COLUMN_MAP: ClassVar[dict] = {}
    _JSON_COLUMNS: ClassVar[tuple] = ()

    def to_row(self) -> dict:
        row = {}
        for item in fields(self):
            column = self._COLUMN_MAP.get(item.name, item.name)
            value = getattr(self, item.name)
            row[column] = _dump(value) if column in self._JSON_COLUMNS else value
        return row

    @classmethod
    def from_row(cls, row: Mapping[str, Any]):
        data = {}
        reverse = {column: name for name, column in cls._COLUMN_MAP.items()}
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
    """One program's queue row and deterministic-loop ledger."""

    queue_key: str = ""
    program: str | None = None
    words: str = ""
    note: str = ""
    queue_class: str = "important"
    care: str = "flexible"
    state: str = "active"
    unlined: int = 0
    lines_min: int | None = None
    lines_max: int | None = None
    lines_fixed: int | None = None
    audit_level: str | None = None
    audit_final: int = 0
    cap_pool: str | None = None
    cap_kind: str | None = None
    cap_value: float | None = None
    cap_unit: str | None = None
    start_cmd: tuple = ()
    sort_order: int = 0
    pinned_until: float | None = None
    pinned_directive_id: str | None = None
    stand_since: float | None = None
    last_steer_at: float | None = None
    line_change_at: float | None = None
    start_attempted: int = 0
    started_root: str | None = None
    line_credit_initialized: int = 0
    window_ledger: dict = field(default_factory=dict)
    demand_exposure: tuple = ()
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""
    source: str = ""

    _COLUMN_MAP: ClassVar[dict] = {"queue_class": "class", "start_cmd": "start_cmd_json",
                                   "window_ledger": "window_ledger_json",
                                   "demand_exposure": "demand_exposure_json"}
    _JSON_COLUMNS: ClassVar[tuple] = ("start_cmd_json", "window_ledger_json", "demand_exposure_json")


@dataclass(frozen=True)
class HoldRecord(_Record):
    """One program hold and its release rule."""

    hold_id: str = ""
    queue_key: str = ""
    program: str | None = None
    state: str = "active"
    owner_kind: str = "dan"
    held_at: float = 0.0
    release_kind: str = "resume"
    release_at: float | None = None
    reason_text: str = ""
    released_at: float | None = None
    released_by: str | None = None
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""


@dataclass(frozen=True)
class SpikeRecord(_Record):
    """One planned heavy-spend spike."""

    spike_id: str = ""
    label: str = ""
    starts_at: float = 0.0
    release_by: float = 0.0
    pace: float = 1.0
    state: str = "pending"
    first_spend_at: float | None = None
    cancelled_at: float | None = None
    cancelled_by: str | None = None
    note: str = ""
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""


@dataclass(frozen=True)
class LadderRecord(_Record):
    """One caller-scoped ladder header."""

    ladder_id: str = ""
    scope_kind: str = "global"
    scope_key: str = "*"
    ladder_name: str = ""
    roles: tuple = ()
    enabled: int = 1
    pinned: int = 0
    no_chinese: int = 0
    version: int = 1
    updated_at: float = 0.0
    updated_by: str = ""
    source: str = ""

    _COLUMN_MAP: ClassVar[dict] = {"roles": "roles_json"}
    _JSON_COLUMNS: ClassVar[tuple] = ("roles_json",)


@dataclass(frozen=True)
class LadderRung(_Record):
    """One ordered rung of a ladder, with its upstream tier and route references."""

    ladder_id: str = ""
    tier: str = "preferred"
    ordinal: int = 0
    agent: str = ""
    model: str = ""
    effort: str = ""
    account: str = ""
    route_pool: str = ""
    cash_route_ok: int = 0
    banned: int = 0


@dataclass(frozen=True)
class DirectiveRecord(_Record):
    """One immutable directive revision with its explicit omitted-field presence flags."""

    directive_id: str = ""
    payload_sha256: str = ""
    look_id: str = ""
    program: str = ""
    verb: str = "run"
    disposition: str = "effective"
    supersedes_directive_id: str | None = None
    has_lines: int = 0
    lines: int | None = None
    lines_held_by_dan: int = 0
    has_audit_level: int = 0
    audit_level: str | None = None
    has_seats: int = 0
    has_closed_families: int = 0
    closed_families: tuple = ()
    has_wait: int = 0
    wait_until: float | None = None
    wait_reason: str = ""
    wait_account: str = ""
    why: str = ""
    rendered_text: str = ""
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
class ActuationRecord(_Record):
    """One durable actuation and recovery row."""

    actuation_id: str = ""
    look_id: str = ""
    slot: int = 0
    kind: str = "steer"
    subject: str = ""
    mode: str = "live"
    submission_state: str = "planned"
    application_state: str = "pending"
    directive_id: str | None = None
    message_id: str | None = None
    policy_version: int | None = None
    line_changed: int = 0
    seat_changed: int = 0
    credit_at_change: dict = field(default_factory=dict)
    line_credit_at_change: dict = field(default_factory=dict)
    started_root: str | None = None
    pool: str = ""
    selected_account: str = ""
    target_account: str = ""
    decision_kind: str = ""
    decision_sequence: int = 0
    edge_anchor: float | None = None
    notice_actuation_id: str | None = None
    batch_sequence: int = 0
    owner_pid: int | None = None
    owner_start_ticks: int | None = None
    owner_boot_id: str = ""
    child_pid: int | None = None
    child_pgid: int | None = None
    child_start_ticks: int | None = None
    child_boot_id: str = ""
    resolution_basis: str = ""
    error_code: str = ""
    detail: dict = field(default_factory=dict)
    at: float = 0.0

    _COLUMN_MAP: ClassVar[dict] = {"credit_at_change": "credit_at_change_json",
                                   "line_credit_at_change": "line_credit_at_change_json",
                                   "detail": "detail_json"}
    _JSON_COLUMNS: ClassVar[tuple] = ("credit_at_change_json", "line_credit_at_change_json", "detail_json")


@dataclass(frozen=True)
class PriceRun(_Record):
    """One deterministic pricing run header."""

    run_id: str = ""
    look_id: str | None = None
    program: str | None = None
    seed: int = 1
    basis_fingerprint: str = ""
    schema_version: str = "allocator-price-run/1"
    created_at: float = 0.0
    duration_ms: int = 0


@dataclass(frozen=True)
class PriceCell(_Record):
    """One priced cell: an opaque id plus separate typed coordinates, never a packed key."""

    cell_id: str = ""
    run_id: str = ""
    program: str = ""
    ladder: str = ""
    role: str = ""
    agent: str = ""
    model: str = ""
    effort: str = ""
    account: str = ""
    pool: str = ""
    window_id: str = ""
    mean_rate: float | None = None
    p90_rate: float | None = None
    evidence_label: str = "unmeasured"
    speed_value: float | None = None
    speed_label: str = "prior"
    fallback_code: str = ""


@dataclass(frozen=True)
class ArtifactRecord(_Record):
    """One registered look/problem/cockpit artifact."""

    artifact_id: str = ""
    look_id: str = ""
    artifact_kind: str = "look_snapshot"
    path: str = ""
    sha256: str = ""
    size_bytes: int = 0
    schema_name: str = ""
    reclaim_eligible: int = 0
    created_at: float = 0.0


@dataclass(frozen=True)
class NoticeRecord(_Record):
    """One typed cockpit or manager notice."""

    notice_id: str = ""
    look_id: str = ""
    scope: str = "cockpit_note"
    code: str = "other"
    state: str = "active"
    severity: str = "info"
    subject_program: str | None = None
    subject_pool: str = ""
    subject_seat: str = ""
    subject_role: str = ""
    signature_sha256: str = ""
    observed_count: int = 1
    batch_sequence: int = 0
    first_seen_at: float = 0.0
    last_seen_at: float = 0.0
    cleared_at: float | None = None
    margin_value: float | None = None
    headline: str = ""
    detail: dict = field(default_factory=dict)

    _COLUMN_MAP: ClassVar[dict] = {"detail": "detail_json"}
    _JSON_COLUMNS: ClassVar[tuple] = ("detail_json",)


@dataclass(frozen=True)
class AllocatorReport(_Record):
    """The typed cockpit envelope (``allocator_report/1``) built from one WAL snapshot."""

    schema: str = "allocator_report/1"
    as_of: float = 0.0
    coverage: dict = field(default_factory=dict)
    generation: dict = field(default_factory=dict)
    look_id: str | None = None
    look_state: dict = field(default_factory=dict)
    programs: tuple = ()
    spikes: tuple = ()
    notices: tuple = ()
    artifacts: tuple = ()
