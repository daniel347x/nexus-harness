#!/usr/bin/env python3
"""oc_stamp.py — the launch stamp and the send stamp: what a session is for and what woke it, written at the source.

The shared contract of the launch-stamp program ([ap:CLOD2S]): the launchers and senders write these values (Piece A),
the usage ledger and History read them back (Piece B). The row codebook and its projections come from the sole
`config/stamp_rows.json` registry, loaded here through stdlib `json`; the stamp functions themselves stay pure and
never raise on bad input (`oc.sh stamp --rows`, main, is the one printer).

  · The LAUNCH STAMP is seven flat keys (LAUNCH_KEYS) in a Claude seat's launch `labels` and in an OpenCode session's
    `metadata`: `stamp_v` (1), `row` (the codebook row · sub-row code the launcher intends, ROWS), `row_by` (`default` ·
    `role` · `override`), `leg` (1 at a launch), `socket`, `launcher` (LAUNCHERS) and `program`.
  · The SEND STAMP is one object (SEND_KEYS) on a message sent into a session: Claude `receipt["stamp"]`, OpenCode
    `metadata.stamp` on the prompt. `kind` is one of KINDS; `sender` is the caller's session id (or `terminal`, `host`,
    a script's name), `sender_kind` one of SENDER_KINDS; a launch or follow-up names its `socket` and `line` (the line
    of work it serves, engine.meta.vocab's: the session's own launch metadata or labels carry it too).

ROWS is the one list of row codes: the scripts validate `--row` against it, the usage ledger normalizes read rows to
it, and every other place that needs the codes points here (`oc.sh stamp --rows`, or `beacon.snippet ROWS`).

Warn, never refuse: a writer returns its stamp with a list of warnings (an unknown row, kind or launcher is kept as
given; a handle that is not an AP is kept as given); the caller prints at most one ⚠️ line and launches or sends anyway.
The one exception is a launcher's own `--row`, refused before anything is created (row_refusal).
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Set
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any


STAMP_VERSION = 1
LAUNCH_KEYS = ("stamp_v", "row", "row_by", "leg", "socket", "launcher", "program")
SEND_KEYS = ("v", "kind", "sender", "sender_kind", "leg", "socket", "row", "line")   # 8: the host's cap on a stamp

WORK_KINDS: tuple[str, ...] = (
    "conductor", "spec", "implementation", "audit", "remediation", "consolidation",
    "authoring", "research", "prose", "sidecar", "helper", "experiment", "manager", "other",
)
DISPLAY_GROUPS: tuple[str, ...] = ("conductor", "manager", "authors", "auditors", "doing", "other")
ALLOCATOR_BLOCKS: tuple[str, ...] = (
    "implementers", "authors", "findings", "deciding", "conductor", "support", "helpers", "unknown",
)
ALLOCATOR_SEAT_KINDS: tuple[str, ...] = (
    "conductor", "deciding", "exhaustive", "implementer", "recon", "consolidator",
    "navigator", "test_analyst", "helper", "quick_worker",
)
ASSIGNMENT_PURPOSES: tuple[str, ...] = (
    "implementation", "support", "audit", "spec", "conductor", "manager", "helper",
    "research", "prose", "housekeeping", "experiment", "other",
)
RELAY_GROUPS: tuple[str, ...] = ("leg", "audit")

DEFAULT_ROLE_CODES_PATH = Path(__file__).resolve().parents[1] / "config" / "stamp_rows.json"
_DEFAULT_RAW = DEFAULT_ROLE_CODES_PATH
_DEFAULT_RESOLVED = DEFAULT_ROLE_CODES_PATH.resolve()


class InvalidRoleCodesConfig(ValueError):
    """The JSON role-code registry does not conform to the locked schema."""


@dataclass(frozen=True)
class RoleCode:
    code: str
    family: str
    label: str
    seat_role_id: str
    ledger_seat_role: str | None
    work_kind: str
    telemetry_role: str | None
    telemetry_supported: bool
    allocator_seat_kind: str | None
    display_group: str
    allocator_block: str
    assignment_purpose: str
    relay_group: str | None = None
    reply_to_program: bool = False
    reader_only: bool = False
    auto_helper: bool = False


@dataclass(frozen=True)
class _Alias:
    row_code: str
    ledger_seat_role: str | None = None
    work_kind: str | None = None
    allocator_seat_kind: str | None = None
    telemetry_supported: bool = False


@dataclass(frozen=True)
class _Registry:
    rows: Mapping[str, RoleCode]
    families: Mapping[str, RoleCode]
    role_words: Mapping[str, str]
    audit_roles: Mapping[str, tuple[str | None, str]]
    aliases: Mapping[str, _Alias]
    audit_position_rows: tuple[str, ...]
    declared_role_labels: Mapping[str, str]
    t3_row_order: tuple[str, ...]
    t3_names: Mapping[str, str]


_cache: tuple[tuple[Path, int, int], _Registry] | None = None


def _normalize_seat_role(value) -> str:
    return re.sub(r"[\s_-]+", " ", str(value)).strip().casefold()


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise InvalidRoleCodesConfig(f"duplicate JSON object member {key!r}")
        out[key] = value
    return out


def _string(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidRoleCodesConfig(f"{what} must be a non-empty string")
    return value


def _projection(value, what: str, allowed=None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidRoleCodesConfig(f"{what} must be a string or null")
    if value == "":
        return None
    if allowed is not None and value not in allowed:
        raise InvalidRoleCodesConfig(f"{what} has invalid value {value!r}")
    return value


def _enum(value, allowed, what: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise InvalidRoleCodesConfig(f"{what} has invalid value {value!r}")
    return value


def _flag(value, what: str) -> bool:
    if type(value) is not bool:
        raise InvalidRoleCodesConfig(f"{what} must be a boolean")
    return value


def _parse_and_validate(path: Path) -> _Registry:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise InvalidRoleCodesConfig(f"{path}: {error}") from error
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as error:
        raise InvalidRoleCodesConfig(f"{path}: {error}") from error
    if not isinstance(data, dict):
        raise InvalidRoleCodesConfig(f"{path}: the registry must be a JSON object")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise InvalidRoleCodesConfig(f"{path}: schema_version must be the integer 1")
    raw_families = data.get("families")
    if not isinstance(raw_families, dict) or not raw_families:
        raise InvalidRoleCodesConfig(f"{path}: families must be a non-empty object")
    raw_rows = data.get("rows")
    if not isinstance(raw_rows, dict):
        raise InvalidRoleCodesConfig(f"{path}: rows must be an object")

    families: dict[str, RoleCode] = {}
    for code, raw in raw_families.items():
        if not isinstance(code, str) or not code or "." in code:
            raise InvalidRoleCodesConfig(f"{path}: invalid family code {code!r}")
        if not isinstance(raw, dict):
            raise InvalidRoleCodesConfig(f"{path}: family {code!r} must be an object")
        t3_name = raw.get("t3_name")
        if t3_name is not None:
            _string(t3_name, f"{path}: family {code} t3_name")
        families[code] = RoleCode(
            code=code,
            family=code,
            label=_string(raw.get("label"), f"{path}: family {code} label"),
            seat_role_id=_string(raw.get("seat_role_id"), f"{path}: family {code} seat_role_id"),
            ledger_seat_role=_projection(raw.get("ledger_seat_role", ""), f"{path}: family {code} ledger_seat_role"),
            work_kind=_enum(raw.get("work_kind"), WORK_KINDS, f"{path}: family {code} work_kind"),
            telemetry_role=_projection(raw.get("telemetry_role", ""), f"{path}: family {code} telemetry_role"),
            telemetry_supported=_flag(raw.get("telemetry_supported", False), f"{path}: family {code} telemetry_supported"),
            allocator_seat_kind=_projection(raw.get("allocator_seat_kind", ""),
                                            f"{path}: family {code} allocator_seat_kind", ALLOCATOR_SEAT_KINDS),
            display_group=_enum(raw.get("display_group"), DISPLAY_GROUPS, f"{path}: family {code} display_group"),
            allocator_block=_enum(raw.get("allocator_block"), ALLOCATOR_BLOCKS, f"{path}: family {code} allocator_block"),
            assignment_purpose=_enum(raw.get("assignment_purpose"), ASSIGNMENT_PURPOSES,
                                     f"{path}: family {code} assignment_purpose"),
            relay_group=_projection(raw.get("relay_group", ""), f"{path}: family {code} relay_group", RELAY_GROUPS),
            reply_to_program=_flag(raw.get("reply_to_program", False), f"{path}: family {code} reply_to_program"),
            reader_only=_flag(raw.get("reader_only", False), f"{path}: family {code} reader_only"),
        )

    explicit: dict[str, RoleCode] = {}
    for code, raw in raw_rows.items():
        if not isinstance(code, str) or "." not in code:
            raise InvalidRoleCodesConfig(f"{path}: invalid row code {code!r}")
        family = code.partition(".")[0]
        if not family or family not in families:
            raise InvalidRoleCodesConfig(f"{path}: row {code!r} names an unknown family")
        if not isinstance(raw, dict):
            raise InvalidRoleCodesConfig(f"{path}: row {code!r} must be an object")
        fam = families[family]
        explicit[code] = RoleCode(
            code=code,
            family=family,
            label=_string(raw.get("label"), f"{path}: row {code} label"),
            seat_role_id=_string(raw["seat_role_id"], f"{path}: row {code} seat_role_id")
            if "seat_role_id" in raw else fam.seat_role_id,
            ledger_seat_role=_projection(raw["ledger_seat_role"], f"{path}: row {code} ledger_seat_role")
            if "ledger_seat_role" in raw else fam.ledger_seat_role,
            work_kind=_enum(raw["work_kind"], WORK_KINDS, f"{path}: row {code} work_kind")
            if "work_kind" in raw else fam.work_kind,
            telemetry_role=_projection(raw["telemetry_role"], f"{path}: row {code} telemetry_role")
            if "telemetry_role" in raw else fam.telemetry_role,
            telemetry_supported=_flag(raw["telemetry_supported"], f"{path}: row {code} telemetry_supported")
            if "telemetry_supported" in raw else fam.telemetry_supported,
            allocator_seat_kind=_projection(raw["allocator_seat_kind"],
                                            f"{path}: row {code} allocator_seat_kind", ALLOCATOR_SEAT_KINDS)
            if "allocator_seat_kind" in raw else fam.allocator_seat_kind,
            display_group=_enum(raw["display_group"], DISPLAY_GROUPS, f"{path}: row {code} display_group")
            if "display_group" in raw else fam.display_group,
            allocator_block=_enum(raw["allocator_block"], ALLOCATOR_BLOCKS,
                                  f"{path}: row {code} allocator_block")
            if "allocator_block" in raw else fam.allocator_block,
            assignment_purpose=_enum(raw["assignment_purpose"], ASSIGNMENT_PURPOSES,
                                     f"{path}: row {code} assignment_purpose")
            if "assignment_purpose" in raw else fam.assignment_purpose,
            relay_group=_projection(raw["relay_group"], f"{path}: row {code} relay_group", RELAY_GROUPS)
            if "relay_group" in raw else fam.relay_group,
            reply_to_program=_flag(raw["reply_to_program"], f"{path}: row {code} reply_to_program")
            if "reply_to_program" in raw else fam.reply_to_program,
            reader_only=_flag(raw["reader_only"], f"{path}: row {code} reader_only")
            if "reader_only" in raw else fam.reader_only,
        )

    t3_order = data.get("t3_row_order")
    if not isinstance(t3_order, list) or any(not isinstance(name, str) for name in t3_order):
        raise InvalidRoleCodesConfig(f"{path}: t3_row_order must be a list of family names")
    if len(set(t3_order)) != len(t3_order):
        raise InvalidRoleCodesConfig(f"{path}: t3_row_order has a duplicate family")
    t3_families = {code for code, raw in raw_families.items() if raw.get("t3_name")}
    if set(t3_order) != t3_families:
        raise InvalidRoleCodesConfig(f"{path}: t3_row_order must name exactly the families with a t3_name")
    t3_names = {name: raw_families[name]["t3_name"] for name in t3_order}
    if "HELPER" not in families:
        raise InvalidRoleCodesConfig(f"{path}: the HELPER family is required")

    auto: dict[str, RoleCode] = {}
    helper = families["HELPER"]
    for name in t3_order:
        t3 = t3_names[name]
        code = f"HELPER.{t3}"
        if code in auto:
            continue
        if code in explicit:
            raise InvalidRoleCodesConfig(f"{path}: auto helper {code!r} duplicates an explicit row")
        auto[code] = RoleCode(
            code=code, family="HELPER", label=f"helpers of: {t3}",
            seat_role_id=helper.seat_role_id, ledger_seat_role=helper.ledger_seat_role,
            work_kind=helper.work_kind, telemetry_role=helper.telemetry_role,
            telemetry_supported=helper.telemetry_supported, allocator_seat_kind=helper.allocator_seat_kind,
            display_group=helper.display_group, allocator_block=helper.allocator_block,
            assignment_purpose=helper.assignment_purpose, relay_group=helper.relay_group,
            reply_to_program=helper.reply_to_program, reader_only=helper.reader_only, auto_helper=True,
        )

    rows_by_family: dict[str, list[str]] = {}
    for code in explicit:
        rows_by_family.setdefault(code.partition(".")[0], []).append(code)
    ordered: dict[str, RoleCode] = {}
    for code, family in families.items():
        ordered[code] = family
        for row_code in rows_by_family.get(code, ()):
            ordered[row_code] = explicit[row_code]
        if code == "HELPER":
            ordered.update(auto)

    raw_role_words = data.get("role_words")
    if not isinstance(raw_role_words, dict):
        raise InvalidRoleCodesConfig(f"{path}: role_words must be an object")
    role_words: dict[str, str] = {}
    for key, value in raw_role_words.items():
        if not isinstance(key, str) or not key or not isinstance(value, str) or value not in ordered:
            raise InvalidRoleCodesConfig(f"{path}: role_words entry {key!r} is invalid")
        role_words[key] = value

    raw_audit = data.get("audit_roles")
    if not isinstance(raw_audit, dict):
        raise InvalidRoleCodesConfig(f"{path}: audit_roles must be an object")
    audit_roles: dict[str, tuple[str | None, str]] = {}
    for name, body in raw_audit.items():
        if not isinstance(name, str) or not name or not isinstance(body, dict):
            raise InvalidRoleCodesConfig(f"{path}: audit_roles entry {name!r} is invalid")
        position = body.get("position")
        if not isinstance(position, str) or not position:
            raise InvalidRoleCodesConfig(f"{path}: audit role {name!r} needs a position")
        audit_family = body.get("family")
        if audit_family is not None and (not isinstance(audit_family, str) or audit_family not in families):
            raise InvalidRoleCodesConfig(f"{path}: audit role {name!r} names an unknown family")
        audit_roles[name] = (audit_family, position)

    audit_position_rows = data.get("audit_position_rows")
    if (not isinstance(audit_position_rows, list)
            or any(not isinstance(code, str) or not code.startswith("AUDIT.") for code in audit_position_rows)
            or len(set(audit_position_rows)) != len(audit_position_rows)):
        raise InvalidRoleCodesConfig(f"{path}: audit_position_rows must be distinct AUDIT position codes")
    allowed_alias_rows = set(ordered) | set(audit_position_rows)
    declared_role_labels = data.get("declared_role_labels")
    if not isinstance(declared_role_labels, dict):
        raise InvalidRoleCodesConfig(f"{path}: declared_role_labels must be an object")
    for label, canonical in declared_role_labels.items():
        if (not isinstance(label, str) or not label or label != " ".join(label.upper().split())
                or not isinstance(canonical, str) or canonical not in declared_role_labels
                or declared_role_labels[canonical] != canonical):
            raise InvalidRoleCodesConfig(f"{path}: declared role label {label!r} is invalid")

    raw_aliases = data.get("seat_role_aliases")
    if not isinstance(raw_aliases, dict):
        raise InvalidRoleCodesConfig(f"{path}: seat_role_aliases must be an object")
    aliases: dict[str, _Alias] = {}
    for key, body in raw_aliases.items():
        if not isinstance(key, str) or not key or key != _normalize_seat_role(key):
            raise InvalidRoleCodesConfig(f"{path}: alias key {key!r} is not normalized")
        if not isinstance(body, dict):
            raise InvalidRoleCodesConfig(f"{path}: alias {key!r} must be an object")
        aliases[key] = _Alias(
            row_code=_enum(body.get("row_code"), allowed_alias_rows, f"{path}: alias {key} row_code"),
            ledger_seat_role=_projection(body.get("ledger_seat_role", ""),
                                         f"{path}: alias {key} ledger_seat_role"),
            work_kind=_enum(body["work_kind"], WORK_KINDS, f"{path}: alias {key} work_kind")
            if "work_kind" in body else None,
            allocator_seat_kind=_projection(body["allocator_seat_kind"],
                                            f"{path}: alias {key} allocator_seat_kind", ALLOCATOR_SEAT_KINDS)
            if "allocator_seat_kind" in body else None,
            telemetry_supported=_flag(body["telemetry_supported"], f"{path}: alias {key} telemetry_supported")
            if "telemetry_supported" in body else False,
        )

    return _Registry(
        rows=MappingProxyType(dict(ordered)),
        families=MappingProxyType(dict(families)),
        role_words=MappingProxyType(dict(role_words)),
        audit_roles=MappingProxyType(dict(audit_roles)),
        aliases=MappingProxyType(dict(aliases)),
        audit_position_rows=tuple(audit_position_rows),
        declared_role_labels=MappingProxyType(dict(declared_role_labels)),
        t3_row_order=tuple(t3_order),
        t3_names=MappingProxyType(dict(t3_names)),
    )


def _load(path: Path | None = None) -> _Registry:
    global _cache
    if path is None and Path(DEFAULT_ROLE_CODES_PATH) == _DEFAULT_RAW:
        resolved = _DEFAULT_RESOLVED
    else:
        resolved = Path(path if path is not None else DEFAULT_ROLE_CODES_PATH).resolve()
    try:
        stat = resolved.stat()
    except OSError as error:
        raise InvalidRoleCodesConfig(f"{resolved}: {error}") from error
    key = (resolved, stat.st_mtime_ns, stat.st_size)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    registry = _parse_and_validate(resolved)
    _cache = (key, registry)
    return registry


class _LiveRows(Mapping):
    """Read-only code -> label view backed by the live catalog."""

    def __getitem__(self, code: str) -> str:
        return _load().rows[code].label

    def __iter__(self):
        return iter(_load().rows)

    def __len__(self) -> int:
        return len(_load().rows)


class _LiveT3RowNames(Mapping):
    """Read-only family -> t3 row name view backed by the live registry, in its t3_row_order."""

    def __getitem__(self, family: str) -> str:
        return _load().t3_names[family]

    def __iter__(self):
        return iter(_load().t3_row_order)

    def __len__(self) -> int:
        return len(_load().t3_row_order)


class _LiveMapping(Mapping):
    """Read-only view of one live registry mapping (role_words, audit_roles), read fresh from _load()."""

    def __init__(self, source):
        self._source = source

    def __getitem__(self, key):
        return self._source()[key]

    def __iter__(self):
        return iter(self._source())

    def __len__(self) -> int:
        return len(self._source())


class _LiveFlagSet(Set):
    """Read-only set view of the live registry's flagged rows, read fresh from _load()."""

    def __init__(self, source):
        self._source = source

    def __contains__(self, value) -> bool:
        return value in self._source()

    def __iter__(self):
        return iter(self._source())

    def __len__(self) -> int:
        return len(self._source())

    @classmethod
    def _from_iterable(cls, it):
        return frozenset(it)


def _lookup(rows: Mapping[str, RoleCode], code: str) -> RoleCode | None:
    text = code.strip()
    if not text:
        return None
    row = rows.get(text)
    if row is not None:
        return row
    folded = text.casefold()
    for key, value in rows.items():
        if key.casefold() == folded:
            return value
    return None


ROWS: Mapping[str, str] = _LiveRows()
T3_ROW_NAMES: Mapping[str, str] = _LiveT3RowNames()
READER_ONLY_ROWS: Set[str] = _LiveFlagSet(
    lambda: frozenset(code for code, row in _load().rows.items() if row.reader_only))
AUTO_HELPER_ROWS: Set[str] = _LiveFlagSet(
    lambda: frozenset(code for code, row in _load().rows.items() if row.auto_helper))
ROLE_ROWS: Mapping[str, str] = _LiveMapping(lambda: _load().role_words)
AUDIT_ROLES: Mapping[str, tuple[str | None, str]] = _LiveMapping(lambda: _load().audit_roles)


# @beacon[
#   id=oc-stamp@catalog,
#   slice_labels=opc-claude-seats,opc-data-map,
#   kind=ast,
#   comment=The one immutable code -> RoleCode catalog from config/stamp_rows.json, over the sole (resolved path, mtime_ns, size) cache: the default path skips resolve() and returns the identical cached MappingProxyType while an explicit or monkeypatched path resolves fresh and a live edit reloads in the same process.,
# ]
def catalog(*, path: Path | None = None) -> Mapping[str, RoleCode]:
    """Return the immutable catalog from the sole JSON registry, sharing the one cache with every reader."""
    return _load(path).rows


def get_row(code: str | None, *, path: Path | None = None) -> RoleCode | None:
    """Case-normalized lookup (exact first, then folded, matching check_row); None if unknown."""
    if code is None or not isinstance(code, str):
        return None
    return _lookup(_load(path).rows, code)


def row_family(row: str | None, *, path: Path | None = None) -> str | None:
    """The family code of a known row, case-normalized through the catalog; None if unknown."""
    role = get_row(row, path=path)
    return role.family if role is not None else None


def ledger_seat_role(row: str | None, *, path: Path | None = None) -> str | None:
    """The historical ledger seat role of one codebook row (empty/absent -> None)."""
    role = get_row(row, path=path)
    return role.ledger_seat_role if role is not None else None


def resolve_seat_role_alias(raw: str | None, *, path: Path | None = None) -> str | None:
    """The ledger seat role of a legacy pre-cutover seat_role token, or None."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    record = _load(path).aliases.get(_normalize_seat_role(raw))
    return record.ledger_seat_role if record is not None else None


# @beacon[
#   id=oc-stamp@resolve_word_row,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Resolve one structured role word from a single live stamp_rows snapshot: explicit alias row_code first then role words fixed audit roles or a generic audit position and a direct row. Meta delegates here without a private role table; historical ledger aliases retain their exact row choices.,
# ]
def resolve_word_row(word: str) -> str | None:
    """The sole registry's row for a structured role word, including historical ledger aliases."""
    key = _normalize_seat_role(word or "")
    if not key or key == "unknown":
        return None
    registry = _load()
    alias = registry.aliases.get(key)
    if alias is not None:
        return alias.row_code
    audit = registry.audit_roles.get(key)
    if audit is not None:
        family, position = audit
        return f"{family or 'AUDIT'}.{position}"
    row = registry.role_words.get(key)
    if row is not None:
        return row
    direct, why = _check_row(word, registry.rows)
    return direct if direct and not why and not registry.rows[direct].reader_only else None


# @beacon[
#   id=oc-stamp@canonical_label_role,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Canonicalize a typed session_role or seat_role label through the live declared_role_labels registry: longest leading word run wins with underscore whitespace and case normalization; strictness and whole-unit auditor aliases are data rather than special cases in Meta.,
# ]
def canonical_label_role(value: str) -> str | None:
    """The longest registered leading role label, or None; never a title heuristic."""
    words = str(value or "").replace("_", " ").upper().split()
    labels = _load().declared_role_labels
    for n in range(len(words), 0, -1):
        found = labels.get(" ".join(words[:n]))
        if found is not None:
            return found
    return None


def seat_role_id(row: str | None, *, path: Path | None = None) -> str | None:
    """The closed snake_case canonical seat-role key of one row, or None."""
    role = get_row(row, path=path)
    return role.seat_role_id if role is not None else None


# @beacon[
#   id=oc-stamp@work_kind,
#   slice_labels=opc-claude-seats,opc-data-map,
#   kind=ast,
#   comment=One row's own work kind and the evidence for it: the exact row (or a known family's default) first with basis "row", then a legacy seat-role alias with basis "seat role", else ("unknown", "no row or seat role"); IMPL.repair_chain reads remediation through its row override.,
# ]
def work_kind(row_code: str | None, seat_role: str | None = None, *,
              path: Path | None = None) -> tuple[str, str]:
    """(kind, basis): a known row or family -> (..., 'row'), a legacy seat role -> (..., 'seat role'), else unknown."""
    registry = _load(path)
    if isinstance(row_code, str) and row_code.strip():
        code = row_code.strip()
        role = _lookup(registry.rows, code)
        if role is not None:
            return role.work_kind, "row"
        family = registry.families.get(code.partition(".")[0].upper())
        if family is not None:
            return family.work_kind, "row"
    if isinstance(seat_role, str) and seat_role.strip():
        record = registry.aliases.get(_normalize_seat_role(seat_role))
        if record is not None and record.work_kind:
            return record.work_kind, "seat role"
    return "unknown", "no row or seat role"


def telemetry_role(row: str | None, *, path: Path | None = None) -> str | None:
    """The canonical telemetry role of one codebook row: a registered row's own value (an explicit empty one stays
    None), else the AUDIT_ position map, then the family, else None."""
    code = str(row or "").strip()
    if not code:
        return None
    registry = _load(path)
    role = _lookup(registry.rows, code)
    if role is not None:
        return role.telemetry_role
    family, _, position = code.partition(".")
    upper = family.upper()
    if upper.startswith("AUDIT_"):
        return {"findings": "FINDINGS AUDITOR", "adjudicator": "ADJUDICATOR"}.get(position, "AUDITOR")
    known = registry.families.get(upper)
    if known is not None and known.telemetry_role:
        return known.telemetry_role
    return None


def telemetry_supported_roles(*, path: Path | None = None) -> frozenset[str]:
    """The live set of telemetry roles whose rows or aliases declare support."""
    registry = _load(path)
    roles = {row.telemetry_role for row in registry.rows.values()
             if row.telemetry_supported and row.telemetry_role}
    roles.update(key.upper() for key, record in registry.aliases.items() if record.telemetry_supported)
    return frozenset(roles)


def is_telemetry_supported(role: str | None, *, path: Path | None = None) -> bool:
    """Whether the live registry supports this telemetry role."""
    return role in telemetry_supported_roles(path=path)


# @beacon[
#   id=oc-stamp@allocator_seat_kind,
#   slice_labels=opc-claude-seats,opc-data-map,
#   kind=ast,
#   comment=The solver seat kind for a ledger seat role, in the locked order: the explicit legacy alias table, then the reverse index of rows' ledger_seat_role, then the row= argument, else None; Manager and fork / forklift stay unmapped exactly as the solver expects.,
# ]
def allocator_seat_kind(seat_role: str | None, *, row: str | None = None,
                        path: Path | None = None) -> str | None:
    """The solver's seat kind for a ledger seat role (alias -> row ledger reverse index -> row= -> None)."""
    registry = _load(path)
    key = _normalize_seat_role(seat_role) if isinstance(seat_role, str) and seat_role.strip() else ""
    if key:
        record = registry.aliases.get(key)
        if record is not None:
            return record.allocator_seat_kind
        for role in registry.rows.values():
            if (role.ledger_seat_role and role.allocator_seat_kind
                    and _normalize_seat_role(role.ledger_seat_role) == key):
                return role.allocator_seat_kind
    if row is not None:
        role = get_row(row, path=path)
        if role is not None:
            return role.allocator_seat_kind
    return None


def display_group(row: str | None, *, path: Path | None = None) -> str:
    """The posture display group of one codebook row (known family, AUDIT prefix, else other)."""
    code = str(row or "").strip()
    if not code:
        return "other"
    registry = _load(path)
    role = _lookup(registry.rows, code)
    if role is not None:
        return role.display_group
    family = code.partition(".")[0].upper()
    known = registry.families.get(family)
    if known is not None:
        return known.display_group
    return "auditors" if family.startswith("AUDIT") else "other"


def allocator_block(row: str | None, *, path: Path | None = None) -> str:
    """The allocator block of one codebook row: the live registry loads first (so a corrupt registry fails closed
    even for AUDIT* codes); a registered row's own value wins, else an unregistered AUDIT* row reads by position
    (adjudicator/verdict writer decide, every other audit finds), then the family, else unknown."""
    code = str(row or "").strip()
    if not code:
        return "unknown"
    registry = _load(path)
    role = _lookup(registry.rows, code)
    if role is not None:
        return role.allocator_block
    family, _, position = code.partition(".")
    upper = family.upper()
    if upper.startswith("AUDIT"):
        return "deciding" if position.lower() in ("adjudicator", "verdict_writer") else "findings"
    known = registry.families.get(upper)
    if known is not None and known.allocator_block:
        return known.allocator_block
    return "unknown"


def reply_to_program(row: str | None, *, path: Path | None = None) -> bool:
    """Whether a session in this row answers into the program (ANALYST.wallclock yes, ANALYST.tower no)."""
    role = get_row(row, path=path)
    return bool(role.reply_to_program) if role is not None else False


def descriptor_dict(*, path: Path | None = None) -> dict[str, Any]:
    """A JSON-serializable projection of every family and row for the metadata surface."""
    registry = _load(path)

    def entry(role: RoleCode) -> dict[str, Any]:
        return {
            "code": role.code, "family": role.family, "label": role.label,
            "seat_role_id": role.seat_role_id, "ledger_seat_role": role.ledger_seat_role,
            "work_kind": role.work_kind, "telemetry_role": role.telemetry_role,
            "telemetry_supported": role.telemetry_supported,
            "allocator_seat_kind": role.allocator_seat_kind,
            "display_group": role.display_group, "allocator_block": role.allocator_block,
            "assignment_purpose": role.assignment_purpose, "relay_group": role.relay_group,
            "reply_to_program": role.reply_to_program, "reader_only": role.reader_only,
            "auto_helper": role.auto_helper,
        }

    return {
        "schema_version": 1,
        "families": {code: entry(role) for code, role in registry.families.items()},
        "rows": {code: entry(role) for code, role in registry.rows.items()},
    }


AUDIT_CONTAINERS = (
    (re.compile(r"^chain\b", re.I), "AUDIT_REMED"),
    (re.compile(r"^waypoint\b|\bintegration\s+audit\b", re.I), "AUDIT_WAVE"),
    (re.compile(r"^spec(?:-set)?\s+audit\b", re.I), "AUDIT_SPEC"),
    (re.compile(r"\b(?:fidelity|consolidation)\s+audit\b", re.I), "AUDIT_CONSOL"),
    (re.compile(r"^audit\b", re.I), "AUDIT_IMPL"),
)


LAUNCHERS: tuple[str, ...] = (
    "oc_seat.quick", "oc_seat.dispatch", "oc_seat.fork", "oc_seat.fork_self", "oc_seat.forklift", "oc_seat.warm",
    "oc_launch", "oc_launch.resume", "oc_launch.self_resume", "oc_quick", "oc_view.research", "oc_view.find",
    "oc_view.answer", "oc_relay", "oc_seat.fork_self_conductor", "oc_seat.fork_return_conductor",
)
KINDS: tuple[str, ...] = (
    "launch", "follow-up", "steer", "relay", "question", "recovery", "restart", "quota", "human", "notice",
)
SENDER_KINDS: tuple[str, ...] = (
    "manager", "conductor", "worker", "lead seat", "helper", "fork", "session", "unknown",
    "host", "script", "human", "runtime", "allocator", "inbox",
)
ROW_BY = ("default", "role", "override")

_BARE_HANDLE_LEN = 6   # the legacy bare core: six upper-case ASCII alphanumerics (a bare word is never an AP)
_KIND_ALIASES = {"followup": "follow-up", "follow_up": "follow-up", "follow up": "follow-up"}


def _scalar(value):
    """A label- and metadata-safe scalar: strings, finite numbers, booleans and None pass; anything else is its str()."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    try:
        return str(value)[:2000]
    except Exception:  # noqa: BLE001 — never raise on bad input
        return "<unprintable>"


# @beacon[
#   id=oc-stamp@ap_handle,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The canonical `[ap:CORE]` form (core upper case) of a program or socket handle through anchor_ids.canonical_ap, admitting a bare handle only as the legacy six-character ASCII-alphanumeric core with no lowercase letters (an all-digit core is valid), or None for no handle or one that is not an AP; callers keep a non-AP as given, with a warning.,
# ]
def ap_handle(value) -> str | None:
    """`[ap:k7m2qf]`, `ap:K7M2QF`, `123456` or a bare six-character core with no lowercase letter → `[ap:K7M2QF]`;
    anything else (a UUID, a title, a bare word) → None. The one AP codec decides the spelling; the bare-core rule is
    this caller's own legacy gate."""
    import anchor_ids  # the one AP codec: loaded on first use, never at module import

    if not isinstance(value, str):
        return None
    text = value.strip()
    lowered = text.lower()
    if lowered.startswith("[ap:") or lowered.startswith("ap:"):
        return anchor_ids.canonical_ap(text)
    if len(text) == _BARE_HANDLE_LEN and text.isascii() and text.isalnum() and text == text.upper():
        return anchor_ids.canonical_ap(text)
    return None


def _check_row(code, rows: Mapping[str, RoleCode]) -> tuple[Any, str | None]:
    """(the canonical code, None) for a row known in `rows`; (the value as given, a warning) for an unknown one;
    (None, None) for no row. One registry snapshot in, so a snapshot helper never mixes two generations."""
    if code is None:
        return None, None
    if not isinstance(code, str):
        return _scalar(code), f"row {code!r} is not a string"
    text = code.strip()
    if not text:
        return None, None
    known = _lookup(rows, text)  # exact first, then folded; the first code wins a folded tie
    if known is not None:
        return known.code, None
    return text, f"unknown row {text!r}"


def check_row(code):
    """(the canonical code, None) for a known row; (the value as given, a warning) for an unknown one; (None, None)
    for no row. Case is normalised only to a known code; reader-only rows are known (a writer warns on them itself)."""
    return _check_row(code, _load().rows)


def _row_options(registry: _Registry, *, reader_only: bool = False, verbose: bool = False,
                 include_all: bool = False, cap_flag: str = "--all") -> str:
    """The `FAMILY: .sub1, .sub2, ...` / verbose / `--all` rendering of one registry snapshot's rows."""
    show_reader_only = include_all or reader_only
    show_auto_helpers = include_all
    families: dict[str, list[str]] = {}
    omitted = 0
    for code, role in registry.rows.items():
        if role.reader_only and not show_reader_only:
            omitted += 1
            continue
        if role.auto_helper and not show_auto_helpers:
            omitted += 1
            continue
        families.setdefault(code.split(".", 1)[0], []).append(code)
    lines = []
    if verbose:
        shown_codes = [c for codes in families.values() for c in codes]
        non_space = [len(c) for c in shown_codes if " " not in c]
        width = (max(non_space) if non_space else 16) + 2
        for codes in families.values():
            for code in codes:
                indent = "  " if "." in code else ""
                role = registry.rows[code]
                label = role.label + ("  (reader-only: never passed)" if role.reader_only else "")
                lines.append(f"{indent}{code:<{max(width - len(indent), len(code) + 2)}}{label}")
    else:
        for family, codes in families.items():
            subs = []
            for code in codes:
                if "." in code:
                    sub = "." + code.split(".", 1)[1]
                    if registry.rows[code].reader_only:
                        sub += " (reader-only)"
                    subs.append(sub)
            head = family + (" (reader-only)" if registry.rows[family].reader_only else "")
            lines.append(f"{head}: {', '.join(subs)}" if subs else head)
    if omitted:
        from oc_common import cap_line
        noun = "auto helper" if show_reader_only else "auto/reader-only"
        if tail := cap_line(omitted, flag=cap_flag, noun=noun):
            lines.append(tail)
    return "\n".join(lines)


# @beacon[
#   id=oc-stamp@row_options,
#   slice_labels=opc-optimizer-clock,opc-basic,
#   kind=ast,
#   comment=List the one ROWS vocabulary from the sole config/stamp_rows.json registry, read from one live _load() snapshot per call, including separate ANALYST.wallclock clock work and ANALYST.tower architecture clearance; callers choose existing reader and verbosity projections without inventing row codes.,
# ]
def row_options(*, reader_only: bool = False, verbose: bool = False, include_all: bool = False,
                cap_flag: str = "--all") -> str:
    """ROWS for people, grouped by family.

    Default is compact one line per family (`FAMILY: .sub1, .sub2, ...`), omitting auto-computed
    `HELPER.<parent>` rows (and reader-only rows unless `include_all` or `reader_only`) with one
    `oc_common.cap_line` footer. `verbose=True` prints one code per line with its label;
    `include_all=True` includes auto `HELPER.<parent>` and reader-only rows. One `_load()` snapshot per call.
    """
    return _row_options(_load(), reader_only=reader_only, verbose=verbose, include_all=include_all,
                        cap_flag=cap_flag)


# Refusing, not warning. The Field Notes' headless rule is that an unknown value warns, never refuses, unless refusing
# protects a property you can name; the property here is that every session the Manager starts carries a valid row,
# which the usage telemetry needs. So a launcher refuses an unknown or reader-only --row wherever it takes one, and a
# missing one on the Manager's own launch forms (`required`), before anything is created; elsewhere a missing row keeps
# its default, as before.
# @beacon[
#   id=oc-stamp@row_refusal,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The one check of a launcher's --row against the live JSON registry, from one _load() snapshot per call: (the canonical code, None) when it may be stamped (case folded to a known code; none when not required); (None, the whole refusal) for an unknown or reader-only code, or a missing one where `required` (the Manager's launch forms): what was passed, why it is refused and compact options by family (row_options). The caller prints it and starts nothing.,
# ]
def row_refusal(row, *, required: bool = False, where: str = "",
                nothing: str = "Nothing started.") -> tuple[str | None, str | None]:
    """(code, None) to stamp, or (None, message) to refuse with. `where` names the launch form in a missing-row refusal;
    `nothing` is the caller's own ending (`Nothing started.`, `Nothing written.`, `Nothing sent.`)."""
    registry = _load()
    code, why = _check_row(row, registry.rows)
    if why:
        reason = f"--row {row!r} refused: it is not a codebook row (oc_stamp.ROWS)."
    elif code is not None and registry.rows[code].reader_only:
        reason = f"--row {code!r} refused: a reader-only row, the readers' own label, never stamped at a launch."
    elif code is None and required:
        reason = (f"--row is required here{f' ({where})' if where else ''}: every session the Manager starts carries "
                  "a valid codebook row, which the usage telemetry needs.")
    else:
        return code, None
    return None, (f"❌ {reason} {nothing}\n   Pass --row CODE, the row of this session's own work (FAMILY, or "
                  "FAMILY.sub when you know it). The options, by family (also `oc.sh stamp --rows`):\n"
                  + _row_options(registry, cap_flag="oc.sh stamp --rows --all"))


def check_kind(kind):
    """(the canonical kind, None) for one of KINDS or the reader-only `unknown`; (the value as given, a warning)
    otherwise; (None, None) for no kind."""
    if kind is None:
        return None, None
    if not isinstance(kind, str):
        return _scalar(kind), f"kind {kind!r} is not a string"
    text = kind.strip()
    if not text:
        return None, None
    folded = _KIND_ALIASES.get(text.casefold(), text.casefold())
    if folded in KINDS or folded == "unknown":
        return folded, None
    return text, f"unknown kind {text!r}"


def _check_handle(name, value, warnings):
    if value is None or value == "":
        return None
    canonical = ap_handle(value)
    if canonical:
        return canonical
    warnings.append(f"{name} {value!r} is not an [ap:…] handle")
    return _scalar(value)


def _check_leg(value, warnings, *, default=None):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        try:
            leg = int(value) if not isinstance(value, bool) else None
        except (TypeError, ValueError, OverflowError):
            leg = None
        if leg is not None and leg >= 1 and str(value).strip() == str(leg):
            return leg
        warnings.append(f"leg {value!r} is not an integer ≥ 1")
        return _scalar(value)
    return value


def audit_family(containers) -> str | None:
    """The audit family of a socket's ancestor containers (their names, decoration stripped; Amendment 1): the first
    AUDIT_CONTAINERS pattern any of them matches, in that priority order (a Chain's audits are remediation audits), or
    None when no container places it."""
    names = [re.sub(r"^\W+", "", str(name)).strip() for name in (containers or ()) if isinstance(name, str)]
    for pattern, family in AUDIT_CONTAINERS:
        if any(pattern.search(name) for name in names):
            return family
    return None


# @beacon[
#   id=oc-stamp@role_row,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The default row for a seat's declared role code from the registry's live role_words and audit_roles, read from one _load() snapshot per call: a direct valid codebook row code first, then exact AUDIT_ROLES (with container family from audit_family) or ROLE_ROWS (implementer, spec author, … SUPPORT → SURVEY.support, RECON → RECON_FALLBACK; a remediation implementer IMPL.repair_chain); unknown role words return None rather than substring-guessing.,
# ]
def role_row(role, *, remediation: bool = False, family: str | None = None) -> str | None:
    """The default row for a seat's declared role code (`IMPLEMENTER`, `spec_author`, `PRE-PASS`, `FINDINGS_AUDITOR`,
    or a direct codebook row code like `IMPL.primary`), or None. `family` is the audit family of the socket's
    container (audit_family), for auditors. Unknown role words stay None (never guessed by substring). One `_load()`
    snapshot per call."""
    if not isinstance(role, str):
        return None
    registry = _load()
    key = re.sub(r"[\s_-]+", " ", role).strip().casefold()
    if key in registry.audit_roles:
        fixed, position = registry.audit_roles[key]
        family = fixed or family
        if not family:
            return None
        return f"{family}.{position}" if f"{family}.{position}" in registry.rows else family
    row = registry.role_words.get(key)
    if row is not None:
        return "IMPL.repair_chain" if row == "IMPL.primary" and remediation else row
    direct, why = _check_row(role, registry.rows)
    if direct and not why and not registry.rows[direct].reader_only:
        if direct == "IMPL.primary" and remediation:
            return "IMPL.repair_chain"
        return direct
    return None


# @beacon[
#   id=oc-stamp@t3_helper_row,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Amendment 3: a helper's row from its parent's stamped row, `HELPER.‹the t3 row name›` through the live T3_ROW_NAMES view (ordered by the registry's t3_row_order; IMPL.primary → HELPER.Implementer, AUDIT_REMED.focused → HELPER.Auditor of a remediation (chain round)), read from one _load() snapshot per call; None for no row or an unmapped family, where the caller keeps the launch form (HELPER.quick …).,
# ]
def t3_helper_row(parent_row) -> str | None:
    """`HELPER.‹name›` for a parent's row (`FAMILY` or `FAMILY.sub`), or None when there is no row or T3_ROW_NAMES
    does not map its family. Never raises. One `_load()` snapshot per call."""
    registry = _load()
    row, _ = _check_row(parent_row, registry.rows)
    if not isinstance(row, str):
        return None
    name = registry.t3_names.get(row.split(".", 1)[0].strip().upper())
    return f"HELPER.{name}" if name else None


# @beacon[
#   id=oc-stamp@launch_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The launch stamp a launcher writes into Claude launch labels or OpenCode session metadata: all seven LAUNCH_KEYS, None where unknown (an OpenCode fork must overwrite its base's), plus the warnings to print as one ⚠️ line. ROWS stays the sole live row-code view of config/stamp_rows.json and LAUNCHERS stays launcher identifiers, with the rows read from one _load() snapshot per call; non-program lane attribution comes from config/session_kinds.toml and birth-stamped accounting_owner rather than per-kind ROWS codes. An unknown row or launcher, a reader-only row, a non-AP handle: kept as given, warned, never refused.,
# ]
def launch_stamp(*, launcher, row=None, row_by=None, program=None, socket=None, leg=1) -> tuple[dict, list[str]]:
    """Every LAUNCH_KEY, explicit None where unknown, and the warnings. `row_by` defaults to `default` when a row is
    given without it, and is None when there is no row. One `_load()` snapshot per call."""
    warnings: list[str] = []
    try:
        registry = _load()
        launcher_v = _scalar(launcher.strip() if isinstance(launcher, str) else launcher)
        if launcher_v not in LAUNCHERS:
            warnings.append(f"unknown launcher {launcher!r}")
        row_v, why = _check_row(row, registry.rows)
        if why:
            warnings.append(why)
        elif row_v is not None and registry.rows[row_v].reader_only:
            warnings.append(f"row {row_v} is reader-only")
        row_by_v = None
        if row_v is not None:
            row_by_v = _scalar(row_by) if row_by is not None else "default"
            if row_by_v not in ROW_BY:
                warnings.append(f"unknown row_by {row_by!r}")
        stamp = {
            "stamp_v": STAMP_VERSION,
            "row": row_v,
            "row_by": row_by_v,
            "leg": _check_leg(leg, warnings, default=1),
            "socket": _check_handle("socket", socket, warnings),
            "launcher": launcher_v,
            "program": _check_handle("program", program, warnings),
        }
        return stamp, warnings
    except Exception as e:  # noqa: BLE001 — a stamp problem never refuses a launch
        return ({key: None for key in LAUNCH_KEYS} | {"stamp_v": STAMP_VERSION, "launcher": _scalar(launcher)},
                warnings + [f"launch stamp failed ({type(e).__name__})"])


# @beacon[
#   id=oc-stamp@send_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The send stamp a script or the host puts on one message into a session ({v, kind, sender, sender_kind} plus leg, socket, row and line when known; Claude receipt["stamp"], OpenCode metadata.stamp), with its warnings. kind None is a site that cannot classify (readers fall back to wording); an unknown value is kept as given and warned, never refused. The line arrives cleaned by engine.meta.vocab.,
# ]
def send_stamp(*, kind, sender=None, sender_kind=None, leg=None, socket=None, row=None,
               line=None) -> tuple[dict, list[str]]:
    """`v`, `kind`, `sender`, `sender_kind` always; `leg`, `socket`, `row`, `line` only when given. At most 8 scalar
    keys (the host's cap on a stamp)."""
    warnings: list[str] = []
    try:
        kind_v, why = check_kind(kind)
        if why:
            warnings.append(why)
        elif kind_v == "unknown":
            warnings.append("kind 'unknown' is reader-only")
        sender_kind_v = _scalar(sender_kind.strip() if isinstance(sender_kind, str) else sender_kind)
        if sender_kind_v is not None and sender_kind_v not in SENDER_KINDS:
            warnings.append(f"unknown sender_kind {sender_kind!r}")
        stamp = {"v": STAMP_VERSION, "kind": kind_v, "sender": _scalar(sender), "sender_kind": sender_kind_v}
        if leg is not None:
            stamp["leg"] = _check_leg(leg, warnings)
        if socket is not None and socket != "":
            stamp["socket"] = _check_handle("socket", socket, warnings)
        row_v, why = check_row(row)
        if why:
            warnings.append(why)
        if row_v is not None:
            stamp["row"] = row_v
        if line is not None and line != "":
            stamp["line"] = _scalar(line)
        return stamp, warnings
    except Exception as e:  # noqa: BLE001 — a stamp problem never refuses a send
        return {"v": STAMP_VERSION, "kind": None, "sender": None, "sender_kind": None}, \
            warnings + [f"send stamp failed ({type(e).__name__})"]


def sender_of(who) -> tuple[str, str]:
    """(sender, sender_kind) of a send stamp from oc_managers.caller_identity's answer: the caller's own session id,
    else `terminal`; its kind, written `fork` for a Manager's fork (`fork` true)."""
    who = who if isinstance(who, dict) else {}
    sender = who.get("conversation") or "terminal"
    if who.get("fork"):
        return sender, "fork"
    return sender, who.get("kind") or ("manager" if who.get("manager") else "unknown")


def claude_labels(stamp: dict) -> dict:
    """A launch stamp in Claude launch-label form: the keys whose value is known. A host record's labels are its own
    (immutable, never inherited from a fork's base), so an absent key reads as None and saves one of the 32 slots;
    OpenCode metadata keeps every key, because a fork merges its base's."""
    return {key: value for key, value in (stamp or {}).items() if value is not None}


def _flat(source) -> dict | None:
    """The dict holding the launch keys: a host record's `labels`, an OpenCode session's `metadata`, or itself."""
    if not isinstance(source, dict):
        return None
    if "stamp_v" in source:
        return source
    for key in ("labels", "metadata"):
        inner = source.get(key)
        if isinstance(inner, dict) and "stamp_v" in inner:
            return inner
    return None


# @beacon[
#   id=oc-stamp@read_launch_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Reads a launch stamp back from a host record (labels), a labels dict, an OpenCode session (metadata) or a metadata dict: {v, row, row_by, leg, socket, launcher, program, warnings}, or None when unstamped (no stamp_v). Unknown values come back as given, each with a warning.,
# ]
def read_launch_stamp(source) -> dict | None:
    """The stamp as stored, its values checked (never dropped), or None for an unstamped source."""
    try:
        flat = _flat(source)
        if flat is None:
            return None
        warnings: list[str] = []
        v = flat.get("stamp_v")
        if v != STAMP_VERSION:
            warnings.append(f"stamp_v {v!r} is not {STAMP_VERSION}")
        row, why = check_row(flat.get("row"))
        if why:
            warnings.append(why)
        launcher = flat.get("launcher")
        if launcher is not None and launcher not in LAUNCHERS:
            warnings.append(f"unknown launcher {launcher!r}")
        row_by = flat.get("row_by")
        if row_by is not None and row_by not in ROW_BY:
            warnings.append(f"unknown row_by {row_by!r}")
        out = {
            "v": _scalar(v),
            "row": row,
            "row_by": _scalar(row_by),
            "leg": _check_leg(flat.get("leg"), warnings),
            "socket": _check_handle("socket", flat.get("socket"), warnings),
            "launcher": _scalar(launcher),
            "program": _check_handle("program", flat.get("program"), warnings),
        }
        out["warnings"] = warnings
        return out
    except Exception as e:  # noqa: BLE001 — a reader never raises on bad input
        return {key: None for key in ("v", "row", "row_by", "leg", "socket", "launcher", "program")} | {
            "warnings": [f"launch stamp unreadable ({type(e).__name__})"]}


def _send_source(source) -> dict | None:
    """The stamp object inside a host receipt, an OpenCode message (also under `info`), an inbox item
    (`payload.metadata.stamp`) or the stamp itself."""
    if not isinstance(source, dict):
        return None
    if "v" in source and "kind" in source:
        return source
    stamp = source.get("stamp")
    if isinstance(stamp, dict):
        return stamp
    for holder in (source, source.get("info"), source.get("payload")):
        if isinstance(holder, dict):
            meta = holder.get("metadata")
            if isinstance(meta, dict) and isinstance(meta.get("stamp"), dict):
                return meta["stamp"]
    return None


# @beacon[
#   id=oc-stamp@read_send_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Reads a send stamp back from a host receipt (stamp), an OpenCode message (metadata.stamp, also under info), an inbox item (payload.metadata.stamp) or the stamp itself: {v, kind, sender, sender_kind, leg, socket, row, line, warnings}, or None when unstamped. The host's {"invalid": reason} comes back with that reason as a warning.,
# ]
def read_send_stamp(source) -> dict | None:
    """The send stamp as stored, its values checked (never dropped), or None for an unstamped message."""
    try:
        stamp = _send_source(source)
        if stamp is None:
            return None
        warnings: list[str] = []
        if "invalid" in stamp and "v" not in stamp:
            warnings.append(f"stamp invalid at send: {_scalar(stamp.get('invalid'))}")
        v = stamp.get("v")
        if v != STAMP_VERSION and "invalid" not in stamp:
            warnings.append(f"v {v!r} is not {STAMP_VERSION}")
        kind, why = check_kind(stamp.get("kind"))
        if why:
            warnings.append(why)
        sender_kind = stamp.get("sender_kind")
        if sender_kind is not None and sender_kind not in SENDER_KINDS:
            warnings.append(f"unknown sender_kind {sender_kind!r}")
        row, why = check_row(stamp.get("row"))
        if why:
            warnings.append(why)
        return {
            "v": _scalar(v),
            "kind": kind,
            "sender": _scalar(stamp.get("sender")),
            "sender_kind": _scalar(sender_kind),
            "leg": _check_leg(stamp.get("leg"), warnings),
            "socket": _check_handle("socket", stamp.get("socket"), warnings),
            "row": row,
            "line": _scalar(stamp.get("line")) or None,
            "warnings": warnings,
        }
    except Exception as e:  # noqa: BLE001 — a reader never raises on bad input
        return {key: None for key in SEND_KEYS} | {"warnings": [f"send stamp unreadable ({type(e).__name__})"]}


def warning_line(warnings, what: str = "stamp") -> str | None:
    """The one ⚠️ line a script prints for a stamp's warnings, or None when there are none."""
    if not warnings:
        return None
    return f"⚠️  {what}: " + "; ".join(str(w) for w in warnings) + " (stamped as given)"


# @beacon[
#   id=oc-stamp@main,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`oc.sh stamp --rows`: prints the live ROWS view of config/stamp_rows.json concisely (one line per family, auto HELPER.<parent> and reader-only rows behind --all, full labels behind -v/--verbose), so the row-code catalog is read in one screen without opening this file; non-program session lanes are owned by config/session_kinds.toml and birth-stamped accounting_owner, not per-kind ROWS entries.,
# ]
def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="oc.sh stamp", description="The launch stamp's vocabulary. --rows prints the "
                                 "codebook rows a session can be stamped with (oc_stamp.ROWS): pass one as --row CODE "
                                 "on oc.sh quick and oc.sh seat quick | dispatch | fork | resume.")
    ap.add_argument("--rows", action="store_true", help="row codes by family (one line per family by default)")
    ap.add_argument("-v", "--verbose", action="store_true", help="one code per line with each row's description")
    ap.add_argument("--all", action="store_true", help="include auto-computed HELPER.<parent> and reader-only rows")
    args = ap.parse_args(argv)
    if not args.rows:
        ap.print_help()
        return 2
    hint = "" if args.verbose else "; --verbose for labels"
    print(f"Codebook rows (oc_stamp.ROWS): pass --row FAMILY or FAMILY.sub (e.g. IMPL.primary){hint}.")
    print(row_options(verbose=args.verbose, include_all=args.all))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
