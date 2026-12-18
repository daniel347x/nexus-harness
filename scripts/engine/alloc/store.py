"""Whole-row allocator codecs, versioned writes, and bounded keep operations (step 4).

Steady-state reads never initialize a schema or inspect a Workflowy note or state file. After step 4
raises ``alloc``'s writer and reader floors to 4, admission is enforced by ``Store`` floors alone
with zero legacy import gate, zero look tables, and zero retired ``engine_events`` writes.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import math
import re
import time

from ..store import Store, StoreError
from .models import DirectiveRecord, DirectiveSeat, LadderRung
from .schema import (
    JSON_COLUMNS,
    TABLE_COLUMNS,
    VERSIONED_TABLES,
    ensure,
    present,
)

UNSET = object()
STATES = frozenset(("active", "paused", "stopped", "halted"))
QUEUE_CLASSES = frozenset({"critical", "important", "background"})
QUEUE_CARES = frozenset({"strict", "careful", "flexible", "open"})
HOLD_RELEASE_KINDS = frozenset({"resume", "manual", "sealed", "at"})
HOLD_STATES = frozenset({"active", "released", "lifted"})
LADDER_SCOPE_KINDS = frozenset({"global", "crunch_overlay", "program"})
LADDER_TIERS = frozenset({"preferred", "acceptable", "last_resort"})
FAMILIES = frozenset((
    "claude", "chatgpt", "grok", "kimi", "glm", "go", "ollama", "cmdcode",
    "opendesign", "neon", "openrouter",
))
JSON_FIELDS = frozenset(("closed_families", "role_seats"))
VERB_POLICY_STATE = {"run": "active", "pause": "paused", "halt": "halted", "stop": "stopped"}
POLICY_STATE_VERB = {"active": "run", "paused": "pause", "halted": "halt", "stopped": "stop"}
PRUNE_DIRECTIVE_SECONDS = 90 * 86400
KEEP_JOB_ACTOR = "job:oc-allocator-loop"


class ConflictError(StoreError):
    """The caller's observed version or idempotency key is stale; nothing was committed."""


class CoverageError(StoreError):
    """Allocator storage or an encoded row cannot be read as the contracted authority."""


class ConductorRetiredError(StoreError):
    """The calling Conductor no longer holds the program; the write refused before anything was committed."""


@dataclass(frozen=True)
class PruneResult:
    """One bounded retention pass: the cursor to resume from and what the pass touched."""

    cursor: object = None
    deleted: int = 0
    examined: int = 0
    exhausted: bool = True


def canonical_program(program):
    if not isinstance(program, str):
        raise ValueError("expected a program AP handle")
    text = program.strip().removeprefix("program:")
    match = re.fullmatch(r"\[ap:([A-Za-z0-9]{3,})\]|([A-Za-z0-9]{3,})", text, re.I)
    if not match:
        raise ValueError("expected a program AP handle")
    return f"[ap:{(match[1] or match[2]).upper()}]"


def _parse_optional_program(program) -> str | None:
    if program is None:
        return None
    return canonical_program(program)


def _try_ap_program(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.lower().startswith(("[ap:", "program:[ap:")):
        return None
    return canonical_program(text)


def _normalize_role_key(value) -> str:
    return " ".join(str(value).replace("_", " ").replace("-", " ").casefold().split())


def _authorize_alloc_act(tx, *, allowed_seats, caller=None, env=None) -> tuple[str, str]:
    """Attest caller inside `tx` via I-3 check_caller and verify holds(tx, caller, seat)."""
    from ..state import StateRefused, sessions as state_sessions

    caller_row = state_sessions.check_caller(tx, caller, env)
    sid = str(caller_row["id"])
    seats = tuple(dict.fromkeys(s for s in allowed_seats if s))
    for seat in seats:
        if state_sessions.holds(tx, sid, seat):
            return sid, seat
    raise StateRefused(
        "no_authority",
        f"session {sid!r} holds none of {', '.join(seats)}",
    )


def _program_is_sealed(store, tx, program: str) -> bool:
    """Read Room.program(program, tx=tx, live=False); True iff lifecycle=='sealed', False on not_found, raises on error."""
    from ..room import Room

    ans = Room.over(store).program(program, tx=tx, live=False)
    if not isinstance(ans, dict):
        raise CoverageError(f"Room.program({program}) returned invalid envelope")
    if ans.get("error") or ans.get("ok") is False:
        err = ans.get("error")
        code = err.get("code") if isinstance(err, dict) else ans.get("code")
        if code == "not_found":
            return False
        raise CoverageError(f"Room.program({program}) failed: {err}")
    data = ans.get("data")
    if not isinstance(data, dict):
        raise CoverageError(f"Room.program({program}) returned invalid data")
    return data.get("lifecycle") == "sealed"


def _check_program_not_sealed(store, tx, program: str) -> None:
    """R6 (b): refuse program_already_sealed if Room.program(program, tx) reads sealed."""
    from ..state import StateRefused

    if _program_is_sealed(store, tx, program):
        raise StateRefused("program_already_sealed", f"program {program} is already sealed")


def _reject_unknown_keys(mapping, *, allowed, where: str, extra=()) -> None:
    if not isinstance(mapping, Mapping):
        return
    permitted = frozenset(allowed) | frozenset(extra)
    unknown = sorted(set(mapping) - permitted)
    if unknown:
        raise ValueError(f"{where}: unsupported field(s): {', '.join(unknown)}")


def _normalize_rung_row(rung, *, ladder_id: str) -> dict:
    if isinstance(rung, LadderRung):
        row = rung.to_row()
    elif isinstance(rung, Mapping):
        _reject_unknown_keys(rung, allowed=TABLE_COLUMNS["alloc_ladder_rungs"], where="alloc_ladder_rungs")
        row = dict(rung)
    else:
        raise ValueError("rung must be a LadderRung or mapping")
    row.setdefault("ladder_id", ladder_id)
    if row["ladder_id"] != ladder_id:
        raise ValueError(f"rung ladder_id {row['ladder_id']!r} does not match {ladder_id!r}")
    tier = row.get("tier")
    if tier not in LADDER_TIERS:
        raise ValueError(f"alloc_ladder_rungs.tier must be one of {sorted(LADDER_TIERS)}, got {tier!r}")
    row.setdefault("model", "")
    row.setdefault("effort", "")
    row.setdefault("account", "")
    row.setdefault("route_pool", "")
    row.setdefault("banned", 0)
    return row


def _number(value, name):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _strings(value, name, *, allowed=None):
    if not isinstance(value, (list, tuple, set, frozenset)) or any(
            not isinstance(v, str) or not v.strip() for v in value):
        raise ValueError(f"{name} must be a list of nonempty strings")
    out = sorted(set(value))
    if allowed is not None and set(out) - allowed:
        raise ValueError(f"{name} has unknown values: {', '.join(sorted(set(out) - allowed))}")
    return out


def _seats(value):
    if not isinstance(value, dict) or any(
            not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
            for k, v in value.items()):
        raise ValueError("role_seats must map role names to seat names")
    return {" ".join(k.lower().split()): v for k, v in value.items()}


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _decode(row):
    if row is None:
        return None
    out = dict(row)
    try:
        canonical_program(out["program"])
        if out["state"] not in STATES:
            raise ValueError("unknown policy state")
        if out.get("closed_families") is not None:
            decoded_closed = (
                json.loads(out["closed_families"])
                if isinstance(out["closed_families"], str)
                else out["closed_families"]
            )
            out["closed_families"] = _strings(decoded_closed, "closed_families", allowed=FAMILIES)
        if out.get("role_seats") is not None:
            decoded_seats = (
                json.loads(out["role_seats"])
                if isinstance(out["role_seats"], str)
                else out["role_seats"]
            )
            out["role_seats"] = _seats(decoded_seats)
    except (ValueError, TypeError, KeyError) as error:
        raise CoverageError(f"invalid allocator row: {error}") from error
    return out


def read_policy(store, program):
    """Read an existing whole step-4 policy row without initializing storage."""
    if not present(store):
        return None
    rows = store.read("SELECT * FROM alloc_program_policy WHERE program=?", (canonical_program(program),))
    return _decode(rows[0]) if rows else None


def _at(now=None):
    return _number(time.time() if now is None else now, "now")


def _row_dict(row):
    return dict(row) if row is not None else None


_ALL_COLUMNS = frozenset(name for columns in TABLE_COLUMNS.values() for name in columns)


def _content(row, fields):
    """Merge an optional row mapping with flat keyword fields, keeping only real step-4 table columns."""
    data = dict(row or {})
    for key, value in fields.items():
        if value is not UNSET and key in _ALL_COLUMNS:
            data[key] = value
    return data


def _table_content(table, row, fields):
    """Merge a record-oriented row (decoded ``*_json`` helpers included) with flat fields for ONE table."""
    allowed = TABLE_COLUMNS.get(table, ())
    json_columns = JSON_COLUMNS.get(table, ())

    def pick(src, key):
        if key in json_columns and key.removesuffix("_json") in src:
            return src[key.removesuffix("_json")]
        return src[key]

    data = {key: pick(src, key) for key, src in ((k, row) for k in (row or {})) if key in allowed}
    for key, value in fields.items():
        if value is UNSET or key not in allowed:
            continue
        data[key] = pick(fields, key)
    return data


def _validate_queue_fields(data: dict, *, require_declared: bool) -> None:
    """Enforce declared class and care on alloc_queue writes with no silent defaults and no 'ordinary'."""
    if "class" not in data:
        if require_declared:
            raise ValueError("alloc_queue.class is not recorded: supply critical, important, or background")
    else:
        raw_class = data["class"]
        if raw_class is None or (isinstance(raw_class, str) and not raw_class.strip()):
            if require_declared:
                raise ValueError("alloc_queue.class is not recorded: supply critical, important, or background")
            raise ValueError("alloc_queue.class: use critical, important, or background; 'ordinary' is refused")
        if not isinstance(raw_class, str):
            raise ValueError("alloc_queue.class: use critical, important, or background; 'ordinary' is refused")
        klass = raw_class.strip().lower()
        if klass not in QUEUE_CLASSES:
            raise ValueError("alloc_queue.class: use critical, important, or background; 'ordinary' is refused")
        data["class"] = klass

    if "care" not in data:
        if require_declared:
            raise ValueError("alloc_queue.care is not recorded: supply strict, careful, flexible, or open")
    else:
        raw_care = data["care"]
        if raw_care is None or (isinstance(raw_care, str) and not raw_care.strip()):
            if require_declared:
                raise ValueError("alloc_queue.care is not recorded: supply strict, careful, flexible, or open")
            raise ValueError("alloc_queue.care: use strict, careful, flexible, or open")
        if not isinstance(raw_care, str):
            raise ValueError("alloc_queue.care: use strict, careful, flexible, or open")
        care = raw_care.strip().lower()
        if care not in QUEUE_CARES:
            raise ValueError("alloc_queue.care: use strict, careful, flexible, or open")
        data["care"] = care

    for flag_col in ("unlined", "audit_final"):
        if flag_col in data and data[flag_col] is not None:
            raw_flag = data[flag_col]
            if isinstance(raw_flag, bool) or not isinstance(raw_flag, int) or raw_flag not in (0, 1):
                raise ValueError(f"alloc_queue.{flag_col} must be None, 0, or 1, got {raw_flag!r}")

    for int_col in ("lines_min", "lines_max", "lines_fixed", "demand_lines"):
        if int_col in data and data[int_col] is not None:
            raw_int = data[int_col]
            if isinstance(raw_int, bool) or not isinstance(raw_int, int) or raw_int < 0:
                raise ValueError(f"alloc_queue.{int_col} must be None or a non-negative integer, got {raw_int!r}")

    if "share" in data and data["share"] is not None:
        raw_share = data["share"]
        if isinstance(raw_share, bool) or not isinstance(raw_share, (int, float)):
            raise ValueError(f"alloc_queue.share must be None or a finite number in (0, 1], got {raw_share!r}")
        share_val = float(raw_share)
        if not (math.isfinite(share_val) and 0.0 < share_val <= 1.0):
            raise ValueError(f"alloc_queue.share must be None or a finite number in (0, 1], got {raw_share!r}")
        data["share"] = share_val


def _encode_row(table, data):
    json_columns = JSON_COLUMNS.get(table, ())
    row = {}
    for column, value in data.items():
        if column not in TABLE_COLUMNS.get(table, ()):
            raise ValueError(f"{table} has no column {column!r}")
        if value is None:
            row[column] = None
        elif column in json_columns:
            row[column] = _dump(value)
        else:
            row[column] = value
    return row


def _insert_row(tx, table, data):
    row = _encode_row(table, data)
    keys = tuple(row)
    tx.execute(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
               tuple(row.values()))
    return row


def _update_row(tx, table, key, data, expected_version=UNSET):
    row = _encode_row(table, data)
    clauses = [f"{column}=?" for column in row]
    args = list(row.values())
    where = [f"{column}=?" for column in key]
    where_args = list(key.values())
    if table in VERSIONED_TABLES and "version" not in row:
        clauses.append("version=version+1")
    if expected_version is not UNSET and table in VERSIONED_TABLES:
        where.append("version=?")
        where_args.append(expected_version)
    cursor = tx.execute(f"UPDATE {table} SET {','.join(clauses)} WHERE " + " AND ".join(where),
                        tuple(args + where_args))
    if cursor.rowcount != 1:
        raise ConflictError(f"{table}: stale version or missing row")


# @beacon[
#   id=engine-alloc@Allocator,
#   slice_labels=opc-allocator,opc-mail,opc-engine,
#   kind=ast,
#   comment=Sole writer of the allocator's step-4 SQLite tables: fences all queue/hold/spike/ladder mutators and atomic compound apply_queue_edit inside Store.write('alloc') via I-3 check_caller and holds with R6 (b) sealed checks, R14 program-ladder role uniqueness, nullable unlined/audit_final, and create_hold queue-row program stamping/mismatch refusal, provides R6 (a) Allocator.on_program_sealed(tx, program, caller) and R12 Allocator.release_on_resume(tx, program, caller) for ('alloc', 'state') acts, owns directive commit on ('alloc', 'state'), and runs bounded keep-job passes reconcile_step(limit=50) and prune_step(limit=50).,
# ]
class Allocator:
    """The sole writer of the allocator's step-4 SQLite tables."""

    def __init__(self, store, *, mail=None):
        self.store = store
        self.mail = mail
        ensure(store)

    def ensure_schema(self):
        """Idempotently apply breaking step 4; → this writer."""
        ensure(self.store)
        return self

    @classmethod
    @contextmanager
    def open(cls, path=None):
        """Own one file writer's lifetime."""
        with Store.open(path) as store:
            yield cls(store)

    @classmethod
    def memory(cls):
        """The same writer over the Store's in-memory adapter, for isolated tests."""
        return cls(Store.memory())

    # ------------------------------------------------------------------ directive commit (U6-P12, R9/A16, R15 (c))

    # @beacon[
    #   id=engine-alloc@commit_directive_and_notify,
    #   slice_labels=opc-allocator,opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Sole directive act in one Store.write(('alloc', 'state')) transaction: attests caller via I-3 check_caller and admits role:allocator, role:primary, or attested open non-legacy desk-run via core sessions.active_desk_run (excluding standing role:desk and program:<P>; refusing not_holder; refusing no_authority if a desk-run sets lines_held_by_dan=1; leaving _authorize_alloc_act queue/hold/spike/ladder fences unchanged), enforces strict expected_version CAS (refusing stale_directive naming current_version, zero retry hashing), enforces R15 (c) alloc_queue.lines_fixed for non-primary lines changes (refusing lines_fixed), writes alloc_program_policy by exact omission/carry-forward rules (NULL vs '[]', stop->stopped vs halt->halted, _normalize_role_key rank-0 role_seats), inserts the Mail steer via core I-5 insert_message (sender=caller session, zero delivery copy), and records the effective alloc_directives + alloc_directive_seats rows.,
    # ]
    def commit_directive_and_notify(
        self,
        *,
        program,
        expected_version: int,
        directive: DirectiveRecord = DirectiveRecord(),
        seats: tuple[DirectiveSeat, ...] = (),
        verb=None,
        lines=UNSET,
        has_lines=UNSET,
        closed_families=UNSET,
        line_summary=UNSET,
        message_body: str | None = None,
        caller: str | None = None,
        env: Mapping[str, object] | None = None,
        now=None,
    ):
        """Commit one directive revision, policy row, and core Mail steer in one ``('alloc', 'state')`` transaction."""
        from ..state import StateRefused, messages as state_messages, sessions as state_sessions

        prog = canonical_program(program)
        at = _at(now)
        if type(expected_version) is not int or expected_version < 0:
            raise StateRefused(
                "invalid_argument",
                f"expected_version must be a non-negative integer, got {expected_version!r}",
            )

        if isinstance(directive, DirectiveRecord):
            record = directive
        elif isinstance(directive, Mapping):
            _reject_unknown_keys(
                directive,
                allowed=DirectiveRecord.__dataclass_fields__.keys(),
                where="commit_directive_and_notify.directive",
            )
            record = DirectiveRecord(**dict(directive))
        else:
            raise ValueError("directive must be a DirectiveRecord or mapping")

        if verb is not None and verb is not UNSET:
            record = replace(record, verb=verb)
        if record.verb not in VERB_POLICY_STATE:
            raise ValueError(f"unknown directive verb: {record.verb!r}")

        if has_lines is not UNSET:
            if has_lines:
                raw_lines = record.lines if lines is UNSET else lines
                if type(raw_lines) is not int or raw_lines < 0:
                    raise ValueError("lines must be a non-negative integer when has_lines is set")
                record = replace(record, has_lines=1, lines=raw_lines)
            else:
                if lines not in (UNSET, None):
                    raise ValueError("lines must be omitted or None when has_lines=0")
                record = replace(record, has_lines=0, lines=None)
        elif lines is not UNSET:
            if type(lines) is not int or lines < 0:
                raise ValueError("lines must be a non-negative integer")
            record = replace(record, has_lines=1, lines=lines)
        elif record.has_lines:
            if type(record.lines) is not int or record.lines < 0:
                raise ValueError("directive.lines must be a non-negative integer when has_lines is set")
            record = replace(record, has_lines=1, lines=record.lines)
        else:
            if record.lines is not None:
                raise ValueError("directive.lines must be None when has_lines=0")
            record = replace(record, has_lines=0, lines=None)

        if record.has_audit_level:
            if record.audit_level not in ("thorough", "standard", "light"):
                raise ValueError(f"audit_level must be thorough, standard, or light, got {record.audit_level!r}")
            record = replace(record, has_audit_level=1)
        else:
            if record.audit_level is not None:
                raise ValueError("directive.audit_level must be None when has_audit_level=0")
            record = replace(record, has_audit_level=0, audit_level=None)

        if closed_families is not UNSET:
            validated_closed = tuple(_strings(closed_families, "closed_families", allowed=FAMILIES))
            record = replace(record, has_closed_families=1, closed_families=validated_closed)
        elif record.has_closed_families:
            validated_closed = tuple(_strings(record.closed_families, "closed_families", allowed=FAMILIES))
            record = replace(record, has_closed_families=1, closed_families=validated_closed)
        else:
            if record.closed_families is not None:
                raise ValueError("directive.closed_families must be None when has_closed_families=0")
            record = replace(record, has_closed_families=0, closed_families=None)

        if line_summary is not UNSET:
            if not isinstance(line_summary, str):
                raise ValueError("line_summary must be a string when supplied")
            record = replace(record, has_line_summary=1, line_summary=line_summary)
        elif record.has_line_summary:
            if not isinstance(record.line_summary, str):
                raise ValueError("directive.line_summary must be a string when has_line_summary is set")
            record = replace(record, has_line_summary=1, line_summary=record.line_summary)
        else:
            if record.line_summary is not None:
                raise ValueError("directive.line_summary must be None when has_line_summary=0")
            record = replace(record, has_line_summary=0, line_summary=None)

        if message_body is not None or record.has_message_body:
            body = message_body if message_body is not None else record.message_body
            if not isinstance(body, str) or not body.strip():
                raise StateRefused("invalid_argument", "message_body must be non-empty when supplied")
            record = replace(record, has_message_body=1, message_body=body)
        else:
            if record.message_body is not None:
                raise StateRefused("invalid_argument", "directive.message_body must be None when has_message_body=0")
            record = replace(record, has_message_body=0, message_body=None)

        normalized_seats: list[DirectiveSeat] = []
        for raw_seat in tuple(seats or ()):
            if isinstance(raw_seat, DirectiveSeat):
                seat_obj = raw_seat
            elif isinstance(raw_seat, Mapping):
                _reject_unknown_keys(
                    raw_seat,
                    allowed=DirectiveSeat.__dataclass_fields__.keys(),
                    where="commit_directive_and_notify.seats",
                )
                seat_obj = DirectiveSeat(**dict(raw_seat))
            else:
                raise ValueError("each seat must be a DirectiveSeat or mapping")
            if not isinstance(seat_obj.role_or_ladder, str) or not seat_obj.role_or_ladder.strip():
                raise ValueError("seat.role_or_ladder must be a non-empty string")
            if not isinstance(seat_obj.agent, str) or not seat_obj.agent.strip():
                raise ValueError("seat.agent must be a non-empty string")
            if type(seat_obj.rank_order) is not int or seat_obj.rank_order < 0:
                raise ValueError("seat.rank_order must be a non-negative integer")
            if type(seat_obj.slot_count) is not int or seat_obj.slot_count < 1:
                raise ValueError("seat.slot_count must be an integer >= 1")
            normalized_seats.append(seat_obj)
        seat_records = tuple(normalized_seats)
        has_seats = 1 if (record.has_seats or seat_records) else 0
        record = replace(record, program=prog, has_seats=has_seats)

        with self.store.write(("alloc", "state")) as tx:
            # (1) I-3 caller attestation & hold check first (R9/A16: role:allocator, role:primary, or active open desk-run).
            caller_row = state_sessions.check_caller(tx, caller, env)
            actor_sid = str(caller_row["id"])
            holds_allocator = state_sessions.holds(tx, actor_sid, "role:allocator")
            holds_primary = state_sessions.holds(tx, actor_sid, "role:primary")
            is_active_desk_run = (
                not holds_allocator
                and not holds_primary
                and state_sessions.active_desk_run(tx, caller_row) is not None
            )
            if not (holds_allocator or holds_primary or is_active_desk_run):
                raise StateRefused(
                    "not_holder",
                    f"session {actor_sid!r} holds neither role:allocator nor role:primary (nor an active open desk-run)",
                )
            if record.lines_held_by_dan and is_active_desk_run:
                raise StateRefused(
                    "no_authority",
                    f"active desk-run {actor_sid!r} may not set lines_held_by_dan; "
                    "only role:primary or role:allocator may record Dan-held lines",
                )

            # (2) Read current effective directive and current alloc_program_policy.
            current = tx.execute(
                "SELECT * FROM alloc_directives WHERE program=? AND disposition='effective'",
                (prog,),
            ).fetchone()
            current_version = int(current["directive_version"]) if current is not None else 0
            prev_policy_row = tx.execute(
                "SELECT * FROM alloc_program_policy WHERE program=?",
                (prog,),
            ).fetchone()
            prev_policy = _decode(prev_policy_row) if prev_policy_row is not None else None

            # (3) Strict version CAS (zero retry hashing, zero idempotent replay).
            if expected_version != current_version:
                raise ConflictError(
                    f"stale_directive: expected_version={expected_version}, current_version={current_version}"
                )

            # (4) R15 (c) alloc_queue.lines_fixed check before any write.
            qrow = tx.execute(
                "SELECT lines_fixed FROM alloc_queue WHERE program=?",
                (prog,),
            ).fetchone()
            if record.has_lines and qrow is not None and qrow["lines_fixed"] is not None:
                effective_lines = (
                    int(current["lines"])
                    if (current is not None and current["has_lines"] and current["lines"] is not None)
                    else (
                        int(prev_policy["lines_cap"])
                        if (prev_policy is not None and prev_policy["lines_cap"] is not None)
                        else None
                    )
                )
                if record.lines != effective_lines and not holds_primary:
                    raise StateRefused(
                        "lines_fixed",
                        f"program {prog} has lines_fixed={qrow['lines_fixed']}; only role:primary may change lines",
                    )

            # (5) Write alloc_program_policy by exact omission/carry-forward rules.
            new_version = current_version + 1
            directive_id = f"directive:{prog}:{new_version}"

            policy_closed = (
                list(record.closed_families)
                if record.has_closed_families
                else (prev_policy["closed_families"] if prev_policy is not None else None)
            )
            if has_seats:
                projected_seats: dict[str, str] = {}
                for seat in sorted(
                    seat_records,
                    key=lambda s: (_normalize_role_key(s.role_or_ladder), int(s.rank_order)),
                ):
                    role_key = _normalize_role_key(seat.role_or_ladder)
                    if role_key not in projected_seats:
                        projected_seats[role_key] = str(seat.agent)
                policy_role_seats = projected_seats
            else:
                policy_role_seats = prev_policy["role_seats"] if prev_policy is not None else None
            policy_lines = (
                record.lines
                if record.has_lines
                else (prev_policy["lines_cap"] if prev_policy is not None else None)
            )
            policy_summary = (
                record.line_summary
                if record.has_line_summary
                else (prev_policy["line_summary"] if prev_policy is not None else None)
            )

            policy_data = {
                "program": prog,
                "state": VERB_POLICY_STATE[record.verb],
                "closed_families": policy_closed,
                "role_seats": policy_role_seats,
                "line_summary": policy_summary,
                "lines_cap": policy_lines,
                "updated_by": actor_sid,
                "updated_at": at,
                "version": new_version,
            }
            if prev_policy is None:
                _insert_row(tx, "alloc_program_policy", policy_data)
            else:
                _update_row(
                    tx,
                    "alloc_program_policy",
                    {"program": prog},
                    {k: v for k, v in policy_data.items() if k != "program"},
                    expected_version=prev_policy["version"],
                )

            # (6) Insert steer via core I-5 insert_message in the same ('alloc', 'state') tx.
            if record.has_message_body:
                effective_body = record.message_body
            else:
                from . import render as alloc_render

                effective_body = alloc_render.compose_steer(record, seats=seat_records)

            prev_msg_id = (
                int(current["message_id"])
                if (current is not None and str(current["message_id"]).isdigit())
                else None
            )
            msg, _created = state_messages.insert_message(
                tx,
                key=directive_id,
                kind="steer",
                sender=actor_sid,
                to=f"program:{prog}",
                body=effective_body,
                delivery="steer",
                supersedes=prev_msg_id,
                now=at,
            )

            # (7) Supersede prior effective directive and insert new alloc_directives + seats.
            if current is not None:
                tx.execute(
                    "UPDATE alloc_directives SET disposition='superseded' WHERE directive_id=?",
                    (current["directive_id"],),
                )
            directive_row = {
                "directive_id": directive_id,
                "directive_version": new_version,
                "program": prog,
                "verb": record.verb,
                "disposition": "effective",
                "supersedes_directive_id": current["directive_id"] if current is not None else None,
                "message_id": str(msg["id"]),
                "has_lines": int(bool(record.has_lines)),
                "lines": record.lines if record.has_lines else None,
                "lines_held_by_dan": int(bool(record.lines_held_by_dan)),
                "has_audit_level": int(bool(record.has_audit_level)),
                "audit_level": record.audit_level if record.has_audit_level else None,
                "has_seats": has_seats,
                "has_closed_families": int(bool(record.has_closed_families)),
                "closed_families_json": list(record.closed_families) if record.has_closed_families else None,
                "has_wait": int(bool(record.has_wait)),
                "wait_until": record.wait_until if record.has_wait else None,
                "wait_reason": str(record.wait_reason or ""),
                "wait_account": str(record.wait_account or ""),
                "why": str(record.why or ""),
                "has_line_summary": int(bool(record.has_line_summary)),
                "line_summary": record.line_summary if record.has_line_summary else None,
                "has_message_body": int(bool(record.has_message_body)),
                "message_body": record.message_body if record.has_message_body else None,
                "created_at": at,
                "created_by": actor_sid,
            }
            _insert_row(tx, "alloc_directives", directive_row)
            for seat in seat_records:
                _insert_row(
                    tx,
                    "alloc_directive_seats",
                    {
                        "directive_id": directive_id,
                        "role_or_ladder": seat.role_or_ladder,
                        "rank_order": int(seat.rank_order),
                        "agent": seat.agent,
                        "account": str(seat.account or ""),
                        "slot_count": int(seat.slot_count),
                    },
                )
            stored_policy = _decode(
                tx.execute("SELECT * FROM alloc_program_policy WHERE program=?", (prog,)).fetchone()
            )
            stored_directive = _row_dict(
                tx.execute("SELECT * FROM alloc_directives WHERE directive_id=?", (directive_id,)).fetchone()
            )
            return stored_policy, stored_directive, msg

    # ------------------------------------------------------------------ bounded keep passes (U6-P9)

    # @beacon[
    #   id=engine-alloc@reconcile_step,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=One bounded keep pass (limit=50 per family) strictly over alloc's own rows in one Store.write('alloc') transaction: releases active release_kind='at' holds whose release_at <= now and advances non-cancelled pending/late spikes to late at starts_at or expired at release_by, stamping released_by and updated_by as job:oc-allocator-loop; reads zero other subsystem tables and writes zero engine_events.,
    # ]
    def reconcile_step(self, now=None, *, limit: int = 50) -> dict[str, int]:
        """Advance time-based holds and spike schedules strictly over ``alloc``'s own rows."""
        at = _at(now)
        cap = max(0, int(limit))
        released_holds = 0
        advanced_spikes = 0
        with self.store.write("alloc") as tx:
            if cap > 0:
                due_holds = tx.execute(
                    "SELECT hold_id FROM alloc_holds "
                    "WHERE state = 'active' AND release_kind = 'at' AND release_at IS NOT NULL AND release_at <= ? "
                    "ORDER BY release_at ASC, hold_id ASC LIMIT ?",
                    (at, cap),
                ).fetchall()
                for row in due_holds:
                    released_holds += tx.execute(
                        "UPDATE alloc_holds SET state = 'released', released_at = ?, released_by = ?, "
                        "version = version + 1, updated_at = ?, updated_by = ? WHERE hold_id = ?",
                        (at, KEEP_JOB_ACTOR, at, KEEP_JOB_ACTOR, row["hold_id"]),
                    ).rowcount

                due_spikes = tx.execute(
                    "SELECT spike_id, state, starts_at, release_by FROM alloc_spikes "
                    "WHERE state IN ('pending', 'late') AND cancelled_at IS NULL "
                    "AND ((state = 'pending' AND starts_at <= ?) OR release_by <= ?) "
                    "ORDER BY starts_at ASC, spike_id ASC LIMIT ?",
                    (at, at, cap),
                ).fetchall()
                for row in due_spikes:
                    new_state = "expired" if at >= row["release_by"] else "late"
                    if new_state != row["state"]:
                        advanced_spikes += tx.execute(
                            "UPDATE alloc_spikes SET state = ?, version = version + 1, "
                            "updated_at = ?, updated_by = ? WHERE spike_id = ?",
                            (new_state, at, KEEP_JOB_ACTOR, row["spike_id"]),
                        ).rowcount
        return {"released_holds": released_holds, "advanced_spikes": advanced_spikes}

    # @beacon[
    #   id=engine-alloc@prune_step,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=One bounded 90-day retention pass (limit=50 per family) in one Store.write('alloc') transaction: deletes superseded directives older than 90d (never effective directives or alloc_program_policy), released/lifted holds older than 90d, and expired or cancelled spikes older than 90d, with child rows cascading and zero engine_events writes.,
    # ]
    def prune_step(self, now=None, *, after=None, limit: int = 50) -> PruneResult:
        """Delete at most ``limit`` rows per expired (>90d) family; → PruneResult."""
        at = _at(now)
        cap = max(0, int(limit))
        cutoff = at - PRUNE_DIRECTIVE_SECONDS
        deleted = 0
        examined = 0
        with self.store.write("alloc") as tx:
            if cap > 0:
                dir_rows = tx.execute(
                    "SELECT directive_id FROM alloc_directives "
                    "WHERE disposition = 'superseded' AND created_at < ? "
                    "ORDER BY created_at ASC, directive_id ASC LIMIT ?",
                    (cutoff, cap),
                ).fetchall()
                examined += len(dir_rows)
                for row in dir_rows:
                    deleted += tx.execute(
                        "DELETE FROM alloc_directives WHERE directive_id = ?",
                        (row["directive_id"],),
                    ).rowcount

                hold_rows = tx.execute(
                    "SELECT hold_id FROM alloc_holds "
                    "WHERE state IN ('released', 'lifted') AND released_at IS NOT NULL AND released_at < ? "
                    "ORDER BY released_at ASC, hold_id ASC LIMIT ?",
                    (cutoff, cap),
                ).fetchall()
                examined += len(hold_rows)
                for row in hold_rows:
                    deleted += tx.execute(
                        "DELETE FROM alloc_holds WHERE hold_id = ?",
                        (row["hold_id"],),
                    ).rowcount

                spike_rows = tx.execute(
                    "SELECT spike_id FROM alloc_spikes "
                    "WHERE (state = 'expired' AND release_by < ?) "
                    "OR (cancelled_at IS NOT NULL AND cancelled_at < ?) "
                    "ORDER BY COALESCE(cancelled_at, release_by) ASC, spike_id ASC LIMIT ?",
                    (cutoff, cutoff, cap),
                ).fetchall()
                examined += len(spike_rows)
                for row in spike_rows:
                    deleted += tx.execute(
                        "DELETE FROM alloc_spikes WHERE spike_id = ?",
                        (row["spike_id"],),
                    ).rowcount
        cursor = {
            "pass": (after or {}).get("pass", 0) + 1 if isinstance(after, Mapping) else 1,
            "deleted": deleted,
        }
        return PruneResult(cursor=cursor, deleted=deleted, examined=examined, exhausted=deleted == 0)

    # ------------------------------------------------------------------ R6 (a) seal hook

    # @beacon[
    #   id=engine-alloc@on_program_sealed,
    #   slice_labels=opc-allocator,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=R6 (a) seal-transaction act run inside a caller's Store.write(('alloc', 'state')): removes the sealed program's alloc_queue row and releases every active sealed hold naming it whose every blocker Room.program(B, tx) reads sealed (released_by=caller); any blocker read error raises to roll back the whole seal.,
    # ]
    @staticmethod
    def on_program_sealed(tx, program: str, caller: str, *, now=None) -> dict:
        """Remove `program`'s queue row and release active `sealed` holds whose every blocker reads sealed."""
        from ..state import StateRefused

        tx_mods = getattr(tx, "modules", frozenset())
        if not ({"alloc", "state"} <= set(tx_mods)):
            raise StateRefused(
                "missing_store_module",
                f"Allocator.on_program_sealed requires ('alloc', 'state') transaction, got {sorted(tx_mods)!r}",
            )
        prog = canonical_program(program)
        if not isinstance(caller, str) or not caller.strip():
            raise ValueError("on_program_sealed requires caller session id")
        actor = caller.strip()
        at = _at(now)

        removed_queue = tx.execute(
            "DELETE FROM alloc_queue WHERE program = ?",
            (prog,),
        ).rowcount

        hold_rows = tx.execute(
            """
            SELECT DISTINCT h.hold_id
            FROM alloc_holds h
            JOIN alloc_hold_blockers b ON b.hold_id = h.hold_id
            WHERE h.state = 'active'
              AND h.release_kind = 'sealed'
              AND b.blocker_program = ?
            ORDER BY h.hold_id ASC
            """,
            (prog,),
        ).fetchall()

        released_holds: list[str] = []
        for hrow in hold_rows:
            hold_id = hrow["hold_id"]
            blockers = [
                row["blocker_program"]
                for row in tx.execute(
                    "SELECT blocker_program FROM alloc_hold_blockers WHERE hold_id = ? ORDER BY blocker_program ASC",
                    (hold_id,),
                ).fetchall()
            ]
            if not blockers:
                continue
            sealed_states = [_program_is_sealed(tx.store, tx, blocker) for blocker in blockers]
            if all(sealed_states):
                updated = tx.execute(
                    """
                    UPDATE alloc_holds
                    SET state = 'released',
                        released_at = ?,
                        released_by = ?,
                        version = version + 1,
                        updated_at = ?,
                        updated_by = ?
                    WHERE hold_id = ? AND state = 'active'
                    """,
                    (at, actor, at, actor, hold_id),
                ).rowcount
                if updated == 1:
                    released_holds.append(hold_id)

        return {
            "program": prog,
            "removed_queue": removed_queue,
            "released_holds": released_holds,
        }

    # ------------------------------------------------------------------ R12 resume hook

    # @beacon[
    #   id=engine-alloc@release_on_resume,
    #   slice_labels=opc-allocator,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=R12 resume-transaction act run inside a caller's Store.write(('alloc', 'state')): releases every active resume hold for program on the single alloc_holds.program path (state='released', released_at, released_by=caller, updated_at, updated_by=caller, version=version+1); never lifts manual/sealed/at holds and refuses missing_store_module outside ('alloc', 'state').,
    # ]
    @staticmethod
    def release_on_resume(tx, program: str, caller: str, *, now=None) -> dict:
        """Release active `resume` holds for `program` inside the owning resume act's `('alloc', 'state')` transaction."""
        from ..state import StateRefused

        tx_mods = getattr(tx, "modules", frozenset())
        if not ({"alloc", "state"} <= set(tx_mods)):
            raise StateRefused(
                "missing_store_module",
                f"Allocator.release_on_resume requires ('alloc', 'state') transaction, got {sorted(tx_mods)!r}",
            )
        prog = canonical_program(program)
        if not isinstance(caller, str) or not caller.strip():
            raise ValueError("release_on_resume requires caller session id")
        actor = caller.strip()
        at = _at(now)

        hold_rows = tx.execute(
            """
            SELECT hold_id
            FROM alloc_holds
            WHERE program = ?
              AND state = 'active'
              AND release_kind = 'resume'
            ORDER BY hold_id ASC
            """,
            (prog,),
        ).fetchall()

        released_holds: list[str] = []
        for hrow in hold_rows:
            hold_id = hrow["hold_id"]
            updated = tx.execute(
                """
                UPDATE alloc_holds
                SET state = 'released',
                    released_at = ?,
                    released_by = ?,
                    version = version + 1,
                    updated_at = ?,
                    updated_by = ?
                WHERE hold_id = ? AND state = 'active'
                """,
                (at, actor, at, actor, hold_id),
            ).rowcount
            if updated == 1:
                released_holds.append(hold_id)

        return {
            "program": prog,
            "released_holds": released_holds,
            "changed": bool(released_holds),
        }

    # ------------------------------------------------------------------ fenced per-table CRUD/CAS mutators (U6-P3, R6 (b), R14, WO-8)

    @staticmethod
    def _prepare_create_queue_entry(row, fields, now):
        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_queue"], extra=("start_cmd",), where="create_queue_entry")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_queue"], extra=("start_cmd", "now"), where="create_queue_entry")
        at = _at(fields.get("now", now))
        data = _table_content("alloc_queue", row, fields)
        _validate_queue_fields(data, require_declared=True)
        prog = _parse_optional_program(data.get("program"))
        if prog is not None:
            data["program"] = prog
        if not data.get("queue_key"):
            if prog is not None:
                data["queue_key"] = prog
            else:
                raise ValueError("create_queue_entry needs a queue_key")
        if prog is None:
            prog_from_key = _try_ap_program(data["queue_key"])
            if prog_from_key is not None:
                prog = prog_from_key
                data["program"] = prog
                data["queue_key"] = prog
        data.setdefault("words", "")
        data.setdefault("note", "")
        data.setdefault("state", "active")
        data.setdefault("start_cmd_json", [])
        data.setdefault("sort_order", 0)
        data.setdefault("version", 1)
        return data, prog, at

    def _create_queue_entry_in_tx(self, tx, data, prog, *, at, caller=None, env=None):
        row_data = dict(data)
        allowed = ("role:primary", "role:allocator", f"program:{prog}") if prog else ("role:primary", "role:allocator")
        actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
        if prog is not None:
            _check_program_not_sealed(self.store, tx, prog)
        row_data["updated_at"] = at
        row_data["updated_by"] = actor_sid
        _insert_row(tx, "alloc_queue", row_data)
        return row_data

    @staticmethod
    def _prepare_set_queue_entry(queue_key, row, fields, now):
        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_queue"], extra=("start_cmd",), where="set_queue_entry")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_queue"], extra=("start_cmd", "now"), where="set_queue_entry")
        at = _at(fields.get("now", now))
        data = _table_content("alloc_queue", row, fields)
        _validate_queue_fields(data, require_declared=False)
        data.pop("version", None)
        key = queue_key or data.pop("queue_key", None)
        if not key:
            raise ValueError("set_queue_entry needs a queue_key")
        if "program" in data:
            data["program"] = _parse_optional_program(data["program"])
        return key, data, at

    def _set_queue_entry_in_tx(self, tx, key, data, *, expected_version=UNSET, at, caller=None, env=None):
        row_data = dict(data)
        existing = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?", (key,)).fetchone()
        progs = []
        for candidate in (
            existing["program"] if existing is not None else None,
            row_data.get("program"),
            _try_ap_program(key) if existing is None else None,
        ):
            if candidate is not None and candidate not in progs:
                progs.append(candidate)
        allowed = (
            ("role:primary", "role:allocator", f"program:{progs[0]}")
            if len(progs) == 1
            else ("role:primary", "role:allocator")
        )
        actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
        for prog in progs:
            _check_program_not_sealed(self.store, tx, prog)
        row_data["updated_at"] = at
        row_data["updated_by"] = actor_sid
        _update_row(tx, "alloc_queue", {"queue_key": key}, row_data, expected_version)
        return row_data

    @staticmethod
    def _prepare_create_hold(row, fields, blockers, now):
        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_holds"], extra=("blockers",), where="create_hold")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_holds"], extra=("now",), where="create_hold")
        at = _at(fields.get("now", now))
        data = _table_content("alloc_holds", row, fields)
        if not data.get("hold_id"):
            raise ValueError("create_hold needs a hold_id")
        if not data.get("queue_key"):
            raise ValueError("create_hold needs a queue_key")
        release_kind = data.get("release_kind")
        if not isinstance(release_kind, str) or release_kind not in HOLD_RELEASE_KINDS:
            raise ValueError(f"unknown_release_kind: {release_kind!r}")
        if release_kind == "at":
            if data.get("release_at") is None:
                raise ValueError("release_kind='at' requires release_at")
            data["release_at"] = _number(data["release_at"], "release_at")
        else:
            if data.get("release_at") is not None:
                raise ValueError(f"release_kind={release_kind!r} must not set release_at")
            data["release_at"] = None

        raw_blockers = (row.get("blockers") if isinstance(row, Mapping) and "blockers" in row else ()) if blockers is UNSET else (blockers or ())
        if isinstance(raw_blockers, str):
            raw_blockers = [raw_blockers]
        blocker_list = list(dict.fromkeys(canonical_program(b) for b in raw_blockers))
        if release_kind == "sealed":
            if not blocker_list:
                raise ValueError("sealed hold requires at least one blocker program")
        elif blocker_list:
            raise ValueError(f"release_kind={release_kind!r} does not take blockers")

        prog = _parse_optional_program(data.get("program"))
        if prog is not None:
            data["program"] = prog
        data.setdefault("state", "active")
        if data["state"] not in HOLD_STATES:
            raise ValueError(f"unknown hold state: {data['state']!r}")
        data.setdefault("reason_text", "")
        data["held_at"] = _number(data["held_at"], "held_at") if data.get("held_at") is not None else at
        data.setdefault("version", 1)
        return data, prog, release_kind, blocker_list, at

    def _create_hold_in_tx(self, tx, data, prog, release_kind, blocker_list, *, at, caller=None, env=None):
        from ..state import StateRefused

        row_data = dict(data)
        qrow = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?", (row_data["queue_key"],)).fetchone()
        queue_prog = qrow["program"] if qrow is not None else None
        eff_prog = prog
        if eff_prog is None:
            eff_prog = queue_prog if queue_prog is not None else _try_ap_program(row_data["queue_key"])
        allowed = (
            ("role:primary", "role:allocator", f"program:{eff_prog}")
            if eff_prog
            else ("role:primary", "role:allocator")
        )
        actor_sid, owner_seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
        if queue_prog is not None:
            if prog is None:
                row_data["program"] = queue_prog
            elif prog != queue_prog:
                raise StateRefused(
                    "program_mismatch",
                    f"hold program {prog} contradicts queue entry {row_data['queue_key']!r} program {queue_prog}",
                )
        if eff_prog is not None:
            _check_program_not_sealed(self.store, tx, eff_prog)
        if release_kind == "sealed" and row_data["state"] == "active":
            sealed_flags = [_program_is_sealed(self.store, tx, b) for b in blocker_list]
            if all(sealed_flags):
                raise StateRefused(
                    "all_blockers_already_sealed",
                    f"all blockers are already sealed: {', '.join(blocker_list)}",
                )
        row_data["owner_seat"] = owner_seat
        row_data["created_by"] = actor_sid
        row_data["updated_at"] = at
        row_data["updated_by"] = actor_sid
        _insert_row(tx, "alloc_holds", row_data)
        for blocker in blocker_list:
            _insert_row(tx, "alloc_hold_blockers", {"hold_id": row_data["hold_id"], "blocker_program": blocker})
        return row_data

    @staticmethod
    def _prepare_set_hold(hold_id, row, fields, blockers, now):
        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_holds"], where="set_hold")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_holds"], extra=("now",), where="set_hold")
        at = _at(fields.get("now", now))
        data = _table_content("alloc_holds", row, fields)
        data.pop("version", None)
        data.pop("owner_seat", None)
        data.pop("created_by", None)
        key = hold_id or data.pop("hold_id", None)
        if not key:
            raise ValueError("set_hold needs a hold_id")
        if "program" in data:
            data["program"] = _parse_optional_program(data["program"])
        if "release_kind" in data:
            rk = data["release_kind"]
            if not isinstance(rk, str) or rk not in HOLD_RELEASE_KINDS:
                raise ValueError(f"unknown_release_kind: {rk!r}")
        if "state" in data and data["state"] not in HOLD_STATES:
            raise ValueError(f"unknown hold state: {data['state']!r}")
        if "release_at" in data and data["release_at"] is not None:
            data["release_at"] = _number(data["release_at"], "release_at")

        new_blockers: list[str] | None = None
        if blockers is not UNSET:
            raw_blockers = [blockers] if isinstance(blockers, str) else list(blockers or ())
            new_blockers = list(dict.fromkeys(canonical_program(b) for b in raw_blockers))
        return key, data, new_blockers, at

    def _set_hold_in_tx(self, tx, key, data, new_blockers, *, expected_version=UNSET, at, caller=None, env=None):
        from ..state import StateRefused

        row_data = dict(data)
        hrow = tx.execute("SELECT * FROM alloc_holds WHERE hold_id=?", (key,)).fetchone()
        progs = []
        if hrow is not None:
            if hrow["program"] is not None:
                progs.append(hrow["program"])
            else:
                qrow = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?", (hrow["queue_key"],)).fetchone()
                if qrow is not None and qrow["program"] is not None:
                    progs.append(qrow["program"])
        if row_data.get("program") is not None and row_data["program"] not in progs:
            progs.append(row_data["program"])
        allowed = (
            ("role:primary", "role:allocator", f"program:{progs[0]}")
            if len(progs) == 1
            else ("role:primary", "role:allocator")
        )
        actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
        if hrow is None:
            raise ConflictError("alloc_holds: stale version or missing row")
        eff_prog = row_data["program"] if "program" in row_data else (progs[0] if progs else None)
        eff_kind = row_data.get("release_kind", hrow["release_kind"])
        eff_state = row_data.get("state", hrow["state"])
        if new_blockers is not None:
            eff_blockers = new_blockers
        else:
            eff_blockers = [
                r["blocker_program"]
                for r in tx.execute(
                    "SELECT blocker_program FROM alloc_hold_blockers WHERE hold_id=? ORDER BY blocker_program",
                    (key,),
                ).fetchall()
            ]
        if eff_kind == "sealed" and not eff_blockers:
            raise ValueError("sealed hold requires at least one blocker program")
        if eff_kind != "sealed" and new_blockers:
            raise ValueError(f"release_kind={eff_kind!r} does not take blockers")
        if eff_prog is not None:
            _check_program_not_sealed(self.store, tx, eff_prog)
        if eff_kind == "sealed" and eff_state == "active":
            sealed_flags = [_program_is_sealed(self.store, tx, b) for b in eff_blockers]
            if all(sealed_flags):
                raise StateRefused(
                    "all_blockers_already_sealed",
                    f"all blockers are already sealed: {', '.join(eff_blockers)}",
                )
        row_data["updated_at"] = at
        row_data["updated_by"] = actor_sid
        _update_row(tx, "alloc_holds", {"hold_id": key}, row_data, expected_version)
        if new_blockers is not None:
            tx.execute("DELETE FROM alloc_hold_blockers WHERE hold_id=?", (key,))
            for blocker in new_blockers:
                _insert_row(tx, "alloc_hold_blockers", {"hold_id": key, "blocker_program": blocker})
        return row_data

    @staticmethod
    def _lift_hold_in_tx(tx, *, hold_id, reason: str = "", expected_version=UNSET, at, caller=None, env=None):
        row = tx.execute("SELECT * FROM alloc_holds WHERE hold_id=?", (hold_id,)).fetchone()
        prog = None
        if row is not None:
            prog = row["program"]
            if prog is None:
                qrow = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?", (row["queue_key"],)).fetchone()
                if qrow is not None:
                    prog = qrow["program"]
        allowed = ("role:primary", "role:allocator", f"program:{prog}") if prog else ("role:primary", "role:allocator")
        actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
        if row is None:
            raise ConflictError("unknown_hold")
        if expected_version is not UNSET and row["version"] != expected_version:
            raise ConflictError("stale_hold_version")
        tx.execute(
            "UPDATE alloc_holds SET state='lifted', released_at=?, released_by=?, reason_text=?, "
            "version=version+1, updated_at=?, updated_by=? WHERE hold_id=?",
            (at, actor_sid, reason or row["reason_text"], at, actor_sid, hold_id),
        )
        return _row_dict(tx.execute("SELECT * FROM alloc_holds WHERE hold_id=?", (hold_id,)).fetchone())

    # @beacon[
    #   id=engine-alloc@apply_queue_edit,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Atomic compound queue act inside one Store.write('alloc') transaction: runs optional queue create or CAS update, optional hold create/set/lift/replace (lifting the old active hold and inserting the replacement hold with R6 (b) sealed/blocker checks in the same tx), and optional peer reorder CAS updates with per-row I-3 authorization; any refusal or CAS conflict rolls back every write completely.,
    # ]
    def apply_queue_edit(
        self,
        *,
        create_row=None,
        queue_update=None,
        hold_action=None,
        reorder_updates=(),
        now=None,
        caller=None,
        env=None,
    ) -> dict:
        """Execute one compound queue CLI edit atomically inside a single Store.write('alloc') transaction."""
        if create_row is not None and queue_update is not None:
            raise ValueError("apply_queue_edit cannot take both create_row and queue_update")
        at = _at(now)

        prepared_create = None
        if create_row is not None:
            prepared_create = self._prepare_create_queue_entry(create_row, {}, at)

        prepared_update = None
        if queue_update is not None:
            key, upd_data, _ = self._prepare_set_queue_entry(
                queue_update.get("queue_key"),
                queue_update.get("row"),
                {},
                at,
            )
            prepared_update = (key, upd_data, queue_update.get("expected_version", UNSET))

        prepared_hold = None
        if hold_action is not None:
            op = hold_action.get("op")
            if op == "lift":
                prepared_hold = (
                    "lift",
                    {
                        "hold_id": hold_action["hold_id"],
                        "reason": str(hold_action.get("reason") or ""),
                        "expected_version": hold_action.get("expected_version", UNSET),
                    },
                )
            elif op == "set":
                hkey, hdata, hblockers, _ = self._prepare_set_hold(
                    hold_action.get("hold_id"),
                    hold_action.get("row"),
                    {},
                    hold_action.get("blockers", UNSET),
                    at,
                )
                prepared_hold = ("set", (hkey, hdata, hblockers, hold_action.get("expected_version", UNSET)))
            elif op == "create":
                hdata, hprog, hkind, hblockers, _ = self._prepare_create_hold(
                    hold_action.get("row"),
                    {},
                    hold_action.get("blockers", UNSET),
                    at,
                )
                prepared_hold = ("create", (hdata, hprog, hkind, hblockers))
            elif op == "replace":
                lift_spec = hold_action["lift"]
                create_spec = hold_action["create"]
                hdata, hprog, hkind, hblockers, _ = self._prepare_create_hold(
                    create_spec.get("row"),
                    {},
                    create_spec.get("blockers", UNSET),
                    at,
                )
                prepared_hold = (
                    "replace",
                    (
                        {
                            "hold_id": lift_spec["hold_id"],
                            "reason": str(lift_spec.get("reason") or ""),
                            "expected_version": lift_spec.get("expected_version", UNSET),
                        },
                        (hdata, hprog, hkind, hblockers),
                    ),
                )
            else:
                raise ValueError(f"unknown hold_action op: {op!r}")

        prepared_reorders = []
        for item in reorder_updates or ():
            rkey, rdata, _ = self._prepare_set_queue_entry(
                item.get("queue_key"),
                {"sort_order": item["sort_order"]},
                {},
                at,
            )
            prepared_reorders.append((rkey, rdata, item.get("expected_version", UNSET)))

        result: dict = {"queue": None, "hold": None, "lifted_hold": None, "reordered": []}
        with self.store.write("alloc") as tx:
            if prepared_create is not None:
                data, prog, _ = prepared_create
                result["queue"] = self._create_queue_entry_in_tx(
                    tx, data, prog, at=at, caller=caller, env=env,
                )
            elif prepared_update is not None:
                key, upd_data, exp_ver = prepared_update
                result["queue"] = self._set_queue_entry_in_tx(
                    tx, key, upd_data, expected_version=exp_ver, at=at, caller=caller, env=env,
                )

            if prepared_hold is not None:
                op, payload = prepared_hold
                if op == "lift":
                    result["hold"] = self._lift_hold_in_tx(
                        tx,
                        hold_id=payload["hold_id"],
                        reason=payload["reason"],
                        expected_version=payload["expected_version"],
                        at=at,
                        caller=caller,
                        env=env,
                    )
                elif op == "set":
                    hkey, hdata, hblockers, hexp = payload
                    result["hold"] = self._set_hold_in_tx(
                        tx, hkey, hdata, hblockers, expected_version=hexp, at=at, caller=caller, env=env,
                    )
                elif op == "create":
                    hdata, hprog, hkind, hblockers = payload
                    result["hold"] = self._create_hold_in_tx(
                        tx, hdata, hprog, hkind, hblockers, at=at, caller=caller, env=env,
                    )
                elif op == "replace":
                    lift_info, (hdata, hprog, hkind, hblockers) = payload
                    result["lifted_hold"] = self._lift_hold_in_tx(
                        tx,
                        hold_id=lift_info["hold_id"],
                        reason=lift_info["reason"],
                        expected_version=lift_info["expected_version"],
                        at=at,
                        caller=caller,
                        env=env,
                    )
                    result["hold"] = self._create_hold_in_tx(
                        tx, hdata, hprog, hkind, hblockers, at=at, caller=caller, env=env,
                    )

            for rkey, rdata, rexp in prepared_reorders:
                updated_peer = self._set_queue_entry_in_tx(
                    tx, rkey, rdata, expected_version=rexp, at=at, caller=caller, env=env,
                )
                result["reordered"].append({"queue_key": rkey, **updated_peer})
        return result

    def create_queue_entry(self, *, row=None, now=None, caller=None, env=None, **fields):
        """Insert one step-4 queue row inside an I-3 fenced Store.write('alloc'); → the stored row mapping."""
        data, prog, at = self._prepare_create_queue_entry(row, fields, now)
        with self.store.write("alloc") as tx:
            return self._create_queue_entry_in_tx(tx, data, prog, at=at, caller=caller, env=env)

    def set_queue_entry(self, *, queue_key, row=None, expected_version=UNSET, now=None,
                        caller=None, env=None, **fields):
        """Version-CAS update of one queue row inside an I-3 fenced Store.write('alloc'); → the row mapping written."""
        key, data, at = self._prepare_set_queue_entry(queue_key, row, fields, now)
        with self.store.write("alloc") as tx:
            return self._set_queue_entry_in_tx(
                tx, key, data, expected_version=expected_version, at=at, caller=caller, env=env,
            )

    def remove_queue_entry(self, *, queue_key, expected_version=UNSET, now=None, caller=None, env=None):
        """Delete one queue row after I-3 authorization and version check; → rows removed."""
        _at(now)
        if not queue_key:
            raise ValueError("remove_queue_entry needs a queue_key")
        with self.store.write("alloc") as tx:
            existing = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?", (queue_key,)).fetchone()
            prog = existing["program"] if existing is not None else _try_ap_program(queue_key)
            allowed = ("role:primary", "role:allocator", f"program:{prog}") if prog else ("role:primary", "role:allocator")
            _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
            sql = "DELETE FROM alloc_queue WHERE queue_key=?"
            args = [queue_key]
            if expected_version is not UNSET:
                sql += " AND version=?"
                args.append(expected_version)
            removed = tx.execute(sql, tuple(args)).rowcount
            if removed != 1:
                raise ConflictError("alloc_queue: stale version or missing row")
        return removed

    def create_hold(self, *, row=None, now=None, caller=None, env=None, blockers=UNSET, **fields):
        """Insert one step-4 hold row with I-3 attested owner_seat/created_by and R6 (b) sealed checks."""
        data, prog, release_kind, blocker_list, at = self._prepare_create_hold(row, fields, blockers, now)
        with self.store.write("alloc") as tx:
            return self._create_hold_in_tx(
                tx, data, prog, release_kind, blocker_list, at=at, caller=caller, env=env,
            )

    def set_hold(self, *, hold_id, row=None, expected_version=UNSET, now=None,
                 caller=None, env=None, blockers=UNSET, **fields):
        """Version-CAS update of one hold row with I-3 attestation and R6 (b) sealed checks."""
        key, data, new_blockers, at = self._prepare_set_hold(hold_id, row, fields, blockers, now)
        with self.store.write("alloc") as tx:
            return self._set_hold_in_tx(
                tx, key, data, new_blockers, expected_version=expected_version, at=at, caller=caller, env=env,
            )

    def lift_hold(self, *, hold_id, reason: str = "", now=None, expected_version=UNSET, caller=None, env=None):
        """Release one hold by hand under I-3 attestation; → the stored row mapping."""
        at = _at(now)
        with self.store.write("alloc") as tx:
            return self._lift_hold_in_tx(
                tx, hold_id=hold_id, reason=reason, expected_version=expected_version, at=at, caller=caller, env=env,
            )

    def create_spike(self, *, row=None, now=None, programs=(), families=(), caller=None, env=None, **fields):
        """Insert one step-4 spike with its explicit programs/families under I-3 attestation."""
        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_spikes"], where="create_spike")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_spikes"], extra=("now",), where="create_spike")
        at = _at(fields.get("now", now))
        data = _content(row, fields)
        if not data.get("spike_id"):
            raise ValueError("create_spike needs a spike_id")
        progs = list(dict.fromkeys(canonical_program(p) for p in (programs or ())))
        data.setdefault("note", "")
        if data["note"] is None:
            data["note"] = ""
        data.setdefault("version", 1)
        spike_id = data["spike_id"]
        allowed = (
            ("role:primary", "role:allocator", f"program:{progs[0]}")
            if len(progs) == 1
            else ("role:primary", "role:allocator")
        )
        with self.store.write("alloc") as tx:
            actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
            data["updated_at"] = at
            data["updated_by"] = actor_sid
            _insert_row(tx, "alloc_spikes", data)
            for program in progs:
                _insert_row(tx, "alloc_spike_programs", {"spike_id": spike_id, "program": program})
            for family in families or ():
                _insert_row(tx, "alloc_spike_families", {"spike_id": spike_id, "family": family})
        return data

    def set_spike(self, *, spike_id=None, row=None, expected_version=UNSET, now=None,
                  caller=None, env=None, **fields):
        """Version-CAS update of one spike row under I-3 attestation."""
        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_spikes"], where="set_spike")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_spikes"], extra=("now",), where="set_spike")
        at = _at(fields.get("now", now))
        data = _content(row, fields)
        data.pop("version", None)
        key = spike_id or data.pop("spike_id", None)
        if not key:
            raise ValueError("set_spike needs a spike_id")
        with self.store.write("alloc") as tx:
            covered = [
                r["program"]
                for r in tx.execute("SELECT program FROM alloc_spike_programs WHERE spike_id=?", (key,)).fetchall()
            ]
            allowed = (
                ("role:primary", "role:allocator", f"program:{covered[0]}")
                if len(covered) == 1
                else ("role:primary", "role:allocator")
            )
            actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
            data["updated_at"] = at
            data["updated_by"] = actor_sid
            if data.get("cancelled_at") is not None:
                data["cancelled_by"] = actor_sid
            _update_row(tx, "alloc_spikes", {"spike_id": key}, data, expected_version)
        return data

    def create_ladder(self, *, row=None, rungs=(), now=None, caller=None, env=None, **fields):
        """Insert one step-4 ladder and its ordered rungs under I-3 attestation and R14 uniqueness."""
        from ..state import StateRefused

        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_ladders"], extra=("roles",), where="create_ladder")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_ladders"], extra=("roles", "now"), where="create_ladder")
        at = _at(fields.get("now", now))
        data = _table_content("alloc_ladders", row, fields)
        if not data.get("ladder_id"):
            raise ValueError("create_ladder needs a ladder_id")
        scope_kind = data.get("scope_kind")
        if scope_kind not in LADDER_SCOPE_KINDS:
            raise ValueError(f"alloc_ladders.scope_kind must be one of {sorted(LADDER_SCOPE_KINDS)}, got {scope_kind!r}")
        if scope_kind == "program":
            data["scope_key"] = canonical_program(data.get("scope_key"))
        if "enabled" not in data or data["enabled"] is None or isinstance(data["enabled"], bool) or data["enabled"] not in (0, 1):
            raise ValueError("alloc_ladders.enabled is required and must be 0 or 1")
        if "pinned" not in data or data["pinned"] is None:
            data["pinned"] = 0
        if "roles_json" not in data or not isinstance(data["roles_json"], (list, tuple)):
            raise ValueError("alloc_ladders.roles_json must be a list of role names")
        roles_list = [str(r).strip() for r in data["roles_json"]]
        if any(not r for r in roles_list):
            raise ValueError("alloc_ladders.roles_json entries must be non-empty strings")
        data["roles_json"] = roles_list
        data.setdefault("version", 1)
        normalized_rungs = [_normalize_rung_row(rung, ladder_id=data["ladder_id"]) for rung in (rungs or ())]

        allowed = ("role:primary", f"program:{data['scope_key']}") if scope_kind == "program" else ("role:primary",)
        with self.store.write("alloc") as tx:
            actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
            if scope_kind == "program" and roles_list:
                wanted_roles = {_normalize_role_key(r) for r in roles_list}
                others = tx.execute(
                    "SELECT ladder_id, roles_json FROM alloc_ladders WHERE scope_kind='program' AND scope_key=?",
                    (data["scope_key"],),
                ).fetchall()
                for other in others:
                    other_roles = {_normalize_role_key(r) for r in json.loads(other["roles_json"] or "[]")}
                    overlap = sorted(wanted_roles & other_roles)
                    if overlap:
                        raise StateRefused(
                            "ladder_role_taken",
                            f"program {data['scope_key']} already has ladder {other['ladder_id']!r} covering role(s): {', '.join(overlap)}",
                        )
            data["updated_at"] = at
            data["updated_by"] = actor_sid
            _insert_row(tx, "alloc_ladders", data)
            for rung_row in normalized_rungs:
                _insert_row(tx, "alloc_ladder_rungs", rung_row)
        return data

    def set_ladder(self, *, ladder_id, row=None, expected_version=UNSET, now=None,
                   caller=None, env=None, **fields):
        """Version-CAS update of one ladder header under I-3 attestation and R14 uniqueness."""
        from ..state import StateRefused

        _reject_unknown_keys(row, allowed=TABLE_COLUMNS["alloc_ladders"], extra=("roles",), where="set_ladder")
        _reject_unknown_keys(fields, allowed=TABLE_COLUMNS["alloc_ladders"], extra=("roles", "now"), where="set_ladder")
        at = _at(fields.get("now", now))
        data = _table_content("alloc_ladders", row, fields)
        data.pop("version", None)
        key = ladder_id or data.pop("ladder_id", None)
        if not key:
            raise ValueError("set_ladder needs a ladder_id")
        if "scope_kind" in data and data["scope_kind"] not in LADDER_SCOPE_KINDS:
            raise ValueError(f"alloc_ladders.scope_kind invalid: {data['scope_kind']!r}")
        if "enabled" in data and (data["enabled"] is None or isinstance(data["enabled"], bool) or data["enabled"] not in (0, 1)):
            raise ValueError("alloc_ladders.enabled must be 0 or 1")
        if "roles_json" in data:
            if not isinstance(data["roles_json"], (list, tuple)):
                raise ValueError("alloc_ladders.roles_json must be a list of role names")
            roles_list = [str(r).strip() for r in data["roles_json"]]
            if any(not r for r in roles_list):
                raise ValueError("alloc_ladders.roles_json entries must be non-empty strings")
            data["roles_json"] = roles_list

        with self.store.write("alloc") as tx:
            existing = tx.execute("SELECT * FROM alloc_ladders WHERE ladder_id=?", (key,)).fetchone()
            if existing is not None:
                existing_kind, existing_key = existing["scope_kind"], existing["scope_key"]
                target_kind = data.get("scope_kind", existing_kind)
                if "scope_key" in data and target_kind == "program":
                    data["scope_key"] = canonical_program(data["scope_key"])
                target_key = data.get("scope_key", existing_key)
                if target_kind == "program":
                    target_key = canonical_program(target_key)
                    if "scope_key" in data or target_kind != existing_kind:
                        data["scope_key"] = target_key
                if existing_kind == "program" and target_kind == "program" and existing_key == target_key:
                    allowed = ("role:primary", f"program:{existing_key}")
                else:
                    allowed = ("role:primary",)
            else:
                allowed = ("role:primary",)
            actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
            if existing is None:
                raise ConflictError("alloc_ladders: stale version or missing row")
            eff_kind = data.get("scope_kind", existing["scope_kind"])
            eff_key = data.get("scope_key", existing["scope_key"])
            eff_roles = data["roles_json"] if "roles_json" in data else json.loads(existing["roles_json"] or "[]")
            if eff_kind == "program" and eff_roles:
                wanted_roles = {_normalize_role_key(r) for r in eff_roles}
                others = tx.execute(
                    "SELECT ladder_id, roles_json FROM alloc_ladders WHERE scope_kind='program' AND scope_key=? AND ladder_id != ?",
                    (eff_key, key),
                ).fetchall()
                for other in others:
                    other_roles = {_normalize_role_key(r) for r in json.loads(other["roles_json"] or "[]")}
                    overlap = sorted(wanted_roles & other_roles)
                    if overlap:
                        raise StateRefused(
                            "ladder_role_taken",
                            f"program {eff_key} already has ladder {other['ladder_id']!r} covering role(s): {', '.join(overlap)}",
                        )
            data["updated_at"] = at
            data["updated_by"] = actor_sid
            _update_row(tx, "alloc_ladders", {"ladder_id": key}, data, expected_version)
        return data

    def set_ladder_rungs(self, *, ladder_id, rungs, expected_version=UNSET, now=None, caller=None, env=None):
        """Replace one ladder's rungs under I-3 attestation and version CAS."""
        at = _at(now)
        normalized_rungs = [_normalize_rung_row(rung, ladder_id=ladder_id) for rung in (rungs or ())]
        with self.store.write("alloc") as tx:
            row = tx.execute(
                "SELECT version, scope_kind, scope_key FROM alloc_ladders WHERE ladder_id=?",
                (ladder_id,),
            ).fetchone()
            allowed = (
                ("role:primary", f"program:{row['scope_key']}")
                if (row is not None and row["scope_kind"] == "program")
                else ("role:primary",)
            )
            actor_sid, _seat = _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
            if row is None:
                raise ConflictError("unknown_ladder")
            if expected_version is not UNSET and row["version"] != expected_version:
                raise ConflictError("stale_ladder_version")
            tx.execute("DELETE FROM alloc_ladder_rungs WHERE ladder_id=?", (ladder_id,))
            for rung_row in normalized_rungs:
                _insert_row(tx, "alloc_ladder_rungs", rung_row)
            tx.execute(
                "UPDATE alloc_ladders SET version=version+1, updated_at=?, updated_by=? WHERE ladder_id=?",
                (at, actor_sid, ladder_id),
            )
        return {"ladder_id": ladder_id, "rungs": len(normalized_rungs)}

    def remove_ladder(self, *, ladder_id, expected_version=UNSET, now=None, caller=None, env=None):
        """Delete one ladder and its rungs under I-3 attestation and version CAS."""
        _at(now)
        with self.store.write("alloc") as tx:
            row = tx.execute(
                "SELECT scope_kind, scope_key FROM alloc_ladders WHERE ladder_id=?",
                (ladder_id,),
            ).fetchone()
            allowed = (
                ("role:primary", f"program:{row['scope_key']}")
                if (row is not None and row["scope_kind"] == "program")
                else ("role:primary",)
            )
            _authorize_alloc_act(tx, allowed_seats=allowed, caller=caller, env=env)
            sql = "DELETE FROM alloc_ladders WHERE ladder_id=?"
            args = [ladder_id]
            if expected_version is not UNSET:
                sql += " AND version=?"
                args.append(expected_version)
            if tx.execute(sql, tuple(args)).rowcount != 1:
                raise ConflictError("alloc_ladders: stale version or missing row")
        return 1
