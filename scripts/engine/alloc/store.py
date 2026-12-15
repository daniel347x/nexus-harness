"""Whole-row allocator codecs, versioned writes, and bounded keep operations (step 4).

Steady-state reads never initialize a schema or inspect a Workflowy note or state file. After step 4
raises ``alloc``'s writer and reader floors to 4, admission is enforced by ``Store`` floors alone
with zero legacy import gate, zero look tables, and zero retired ``engine_events`` writes.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
import hashlib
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
    text = str(program or "").strip().removeprefix("program:")
    match = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]|([A-Za-z0-9]+)", text, re.I)
    if not match:
        raise ValueError("expected a program AP handle")
    return f"[ap:{(match[1] or match[2]).upper()}]"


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


def _directive_payload(program: str, expected_version: int, record: DirectiveRecord, seats) -> str:
    """Hash only caller inputs for one step-4 directive commit."""
    payload = {
        "program": program,
        "expected_version": int(expected_version),
        "verb": record.verb,
        "has_lines": int(bool(record.has_lines)),
        "lines": record.lines if record.has_lines else None,
        "lines_held_by_dan": int(bool(record.lines_held_by_dan)),
        "has_audit_level": int(bool(record.has_audit_level)),
        "audit_level": record.audit_level if record.has_audit_level else None,
        "has_seats": int(bool(record.has_seats)),
        "seats": [[str(s.role_or_ladder), int(s.rank_order), str(s.agent), str(s.account), int(s.slot_count)]
                  for s in seats],
        "has_closed_families": int(bool(record.has_closed_families)),
        "closed_families": list(record.closed_families) if record.has_closed_families else None,
        "has_wait": int(bool(record.has_wait)),
        "wait_until": record.wait_until if record.has_wait else None,
        "wait_reason": record.wait_reason,
        "wait_account": record.wait_account,
        "why": record.why,
        "has_line_summary": int(bool(record.has_line_summary)),
        "line_summary": record.line_summary if record.has_line_summary else None,
        "has_message_body": int(bool(record.has_message_body)),
        "message_body": record.message_body if record.has_message_body else None,
    }
    return hashlib.sha256(_dump(payload).encode("utf-8")).hexdigest()


# @beacon[
#   id=engine-alloc@Allocator,
#   slice_labels=opc-allocator,opc-mail,opc-engine,
#   kind=ast,
#   comment=Sole writer of the allocator's 13 step-4 SQLite tables (floors 4/4, zero look tables, zero legacy import gate, zero engine_events writes): owns kept queue/hold/spike/ladder mutators, directive commit on ('alloc', 'state'), and the bounded keep-job passes reconcile_step(limit=50) and prune_step(limit=50) over alloc's own rows only.,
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

    # ------------------------------------------------------------------ directive commit (rebuilt whole in 6f)

    # @beacon[
    #   id=engine-alloc@commit_directive_and_notify,
    #   slice_labels=opc-allocator,opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Commit a step-4 effective directive, its seat rungs, alloc_program_policy, and its Mail steer in one ('alloc', 'state') transaction with zero dropped look/actuation tables or engine_events writes; full I-3 fences and exact retry semantics land in 6f.,
    # ]
    def commit_directive_and_notify(
        self,
        *,
        program,
        directive: DirectiveRecord = DirectiveRecord(),
        seats: tuple[DirectiveSeat, ...] = (),
        expected_version: int | None = None,
        verb=None,
        lines=UNSET,
        has_lines=UNSET,
        closed_families=UNSET,
        line_summary=UNSET,
        message_body: str | None = None,
        updated_by: str = "allocator",
        now=None,
        env=None,
        mail=None,
    ):
        """Commit a step-4 directive, policy row, and Mail steer in one ``('alloc', 'state')`` transaction."""
        prog = canonical_program(program)
        at = _at(now)
        record = directive if isinstance(directive, DirectiveRecord) else DirectiveRecord(**dict(directive))
        if verb is not None and verb is not UNSET:
            record = replace(record, verb=verb)
        if lines is not UNSET:
            record = replace(record, lines=int(lines), has_lines=1)
        if has_lines is not UNSET:
            record = replace(
                record,
                has_lines=1 if has_lines else 0,
                lines=(int(lines) if lines not in (UNSET, None) else record.lines) if has_lines else None,
            )
        if closed_families is not UNSET:
            validated_closed = tuple(_strings(closed_families, "closed_families", allowed=FAMILIES))
            record = replace(record, has_closed_families=1, closed_families=validated_closed)
        if line_summary is not UNSET:
            record = replace(record, has_line_summary=1, line_summary=line_summary)
        if message_body is not None:
            if not isinstance(message_body, str) or not message_body.strip():
                raise ValueError("message_body must be non-empty when supplied")
            record = replace(record, has_message_body=1, message_body=message_body)
        if record.verb not in VERB_POLICY_STATE:
            raise ValueError(f"unknown directive verb: {record.verb!r}")
        seat_records = tuple(seats or ())
        has_seats = 1 if (record.has_seats or seat_records) else 0
        record = replace(record, program=prog, has_seats=has_seats)

        mail_obj = mail if mail is not None else self.mail

        with self.store.write(("alloc", "state")) as tx:
            current = tx.execute(
                "SELECT * FROM alloc_directives WHERE program=? AND disposition='effective'",
                (prog,),
            ).fetchone()
            current_version = int(current["directive_version"]) if current is not None else 0
            if expected_version is not None and int(expected_version) != current_version:
                raise ConflictError("stale_directive_version")
            new_version = current_version + 1
            directive_id = f"directive:{prog}:{new_version}"
            payload_sha256 = _directive_payload(prog, current_version, record, seat_records)

            prev_policy_row = tx.execute(
                "SELECT * FROM alloc_program_policy WHERE program=?",
                (prog,),
            ).fetchone()
            prev_policy = _decode(prev_policy_row) if prev_policy_row is not None else None
            policy_closed = (
                list(record.closed_families)
                if record.has_closed_families
                else (prev_policy["closed_families"] if prev_policy is not None else None)
            )
            if has_seats:
                projected_seats: dict[str, str] = {}
                for seat in sorted(seat_records, key=lambda s: (s.role_or_ladder, int(s.rank_order))):
                    role_key = " ".join(str(seat.role_or_ladder).lower().split())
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
                "updated_by": updated_by,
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

            if record.has_message_body:
                effective_body = record.message_body
            else:
                from . import render as alloc_render

                effective_body = alloc_render.compose_steer(record, seats=seat_records)

            prev_msg_id = int(current["message_id"]) if current is not None and str(current["message_id"]).isdigit() else None
            if mail_obj is not None:
                msg, _created = mail_obj.send(
                    kind="steer",
                    to=f"program:{prog}",
                    key=directive_id,
                    body=effective_body,
                    supersedes=prev_msg_id,
                    env=env,
                    now=at,
                    tx=tx,
                )
            else:
                from ..state import messages as state_messages

                msg, _created = state_messages.send_message(
                    tx,
                    kind="steer",
                    to=f"program:{prog}",
                    key=directive_id,
                    body=effective_body,
                    supersedes=prev_msg_id,
                    env=env,
                    now=at,
                )

            if current is not None:
                tx.execute(
                    "UPDATE alloc_directives SET disposition='superseded' WHERE directive_id=?",
                    (current["directive_id"],),
                )
            directive_row = {
                "directive_id": directive_id,
                "directive_version": new_version,
                "payload_sha256": payload_sha256,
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
                "wait_reason": record.wait_reason,
                "wait_account": record.wait_account,
                "why": record.why,
                "has_line_summary": int(bool(record.has_line_summary)),
                "line_summary": record.line_summary if record.has_line_summary else None,
                "has_message_body": int(bool(record.has_message_body)),
                "message_body": record.message_body if record.has_message_body else None,
                "created_at": record.created_at or at,
                "created_by": record.created_by or updated_by,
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
                        "account": seat.account,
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
    #   comment=One bounded 90-day retention pass (limit=50 per family) in one Store.write('alloc') transaction: deletes superseded directives older than 90d (never effective directives, alloc_program_policy, or alloc_global_closures), released/lifted holds older than 90d, and expired or cancelled spikes older than 90d, with child rows cascading and zero engine_events writes.,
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

    # ------------------------------------------------------------------ conductor helper (replaced by I-3 in 6b)

    def _require_live_conductor(self, tx, program, session):
        """Re-verify the calling Conductor inside the open transaction; replaced by I-3 fences in 6b."""
        prog = canonical_program(program)
        core_bare = prog[4:-1]
        if not tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                          "name='meta_programs'").fetchone():
            raise ConductorRetiredError(f"{prog}: no program authority table")
        row = tx.execute("SELECT status FROM meta_programs WHERE handle=? OR core=? OR core=?",
                         (prog, prog, core_bare)).fetchone()
        if row is None:
            raise ConductorRetiredError(f"{prog}: no program authority row")
        if (row["status"] or "").lower() in ("sealed", "closed"):
            raise ConductorRetiredError(f"{prog}: sealed")
        if tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                      "name='meta_tenures'").fetchone():
            tenure = tx.execute("SELECT session, state, until FROM meta_tenures WHERE program=? "
                                "ORDER BY number DESC LIMIT 1", (prog,)).fetchone()
            if tenure is not None:
                alive = (tenure["session"] == session and tenure["until"] is None
                         and (tenure["state"] or "").lower() not in ("handed_over", "ended", "closed"))
                if not alive:
                    raise ConductorRetiredError(f"{prog}: {session} no longer holds the program")
                return
        if not tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                          "name='seats_tenures'").fetchone():
            raise ConductorRetiredError(f"{prog}: no tenure table")
        cols = {r["name"] for r in tx.execute("PRAGMA table_info(seats_tenures)").fetchall()}
        if "scope" in cols:
            scope_val = f"program:{prog}"
            sql = ("SELECT session FROM seats_tenures WHERE scope=? AND role='conductor' AND session=? "
                   "AND ended_at IS NULL")
            if "state" in cols:
                sql += " AND state='open'"
            seat = tx.execute(sql, (scope_val, session)).fetchone()
        else:
            seat = tx.execute("SELECT session FROM seats_tenures WHERE role=? AND session=? AND ended_at IS NULL",
                              (prog, session)).fetchone()
        if seat is None:
            raise ConductorRetiredError(f"{prog}: {session} holds no live tenure")

    def _check_conductor_programs(self, tx, programs, caller_conductor_session):
        if not caller_conductor_session:
            return
        seen = []
        for value in programs or ():
            if value is None:
                continue
            text = str(value).strip()
            if not text.startswith(("[ap:", "program:")):
                continue
            prog = canonical_program(text)
            if prog not in seen:
                seen.append(prog)
        for prog in seen:
            self._require_live_conductor(tx, prog, caller_conductor_session)

    # ------------------------------------------------------------------ per-table CRUD/CAS mutators

    def create_queue_entry(self, *, row=None, now=None, updated_by: str = "allocator",
                           caller_conductor_session=None, **fields):
        """Insert one step-4 queue row; → the stored row mapping."""
        at = _at(fields.get("now", now))
        data = _table_content("alloc_queue", row, fields)
        _validate_queue_fields(data, require_declared=True)
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        data.setdefault("version", 1)
        with self.store.write("alloc") as tx:
            self._check_conductor_programs(tx, [data.get("program"), data.get("queue_key")],
                                           caller_conductor_session)
            _insert_row(tx, "alloc_queue", data)
        return data

    def set_queue_entry(self, *, queue_key, row=None, expected_version=UNSET, now=None,
                        updated_by: str = "allocator", caller_conductor_session=None, **fields):
        """Version-CAS update of one queue row; → the row mapping written."""
        at = _at(fields.get("now", now))
        data = _table_content("alloc_queue", row, fields)
        _validate_queue_fields(data, require_declared=False)
        data.pop("version", None)
        key = queue_key or data.pop("queue_key", None)
        if not key:
            raise ValueError("set_queue_entry needs a queue_key")
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                existing = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?", (key,)).fetchone()
                self._check_conductor_programs(
                    tx, [existing["program"] if existing else None, data.get("program"), key],
                    caller_conductor_session)
            _update_row(tx, "alloc_queue", {"queue_key": key}, data, expected_version)
        return data

    def remove_queue_entry(self, *, queue_key, expected_version=UNSET, now=None,
                           caller_conductor_session=None):
        """Delete one queue row after its version check; → rows removed."""
        _at(now)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                existing = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?", (queue_key,)).fetchone()
                self._check_conductor_programs(tx, [existing["program"] if existing else None, queue_key],
                                               caller_conductor_session)
            sql = "DELETE FROM alloc_queue WHERE queue_key=?"
            args = [queue_key]
            if expected_version is not UNSET:
                sql += " AND version=?"
                args.append(expected_version)
            removed = tx.execute(sql, tuple(args)).rowcount
            if removed != 1:
                raise ConflictError("alloc_queue: stale version or missing row")
        return removed

    def create_hold(self, *, row=None, now=None, updated_by: str = "allocator",
                    caller_conductor_session=None, **fields):
        """Insert one step-4 hold row; → the stored row mapping."""
        at = _at(fields.get("now", now))
        data = _table_content("alloc_holds", row, fields)
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        data.setdefault("version", 1)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                program, qrow = data.get("program"), None
                if program is None and data.get("queue_key"):
                    qrow = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?",
                                      (data["queue_key"],)).fetchone()
                self._check_conductor_programs(tx, [program, qrow["program"] if qrow else None,
                                                    data.get("queue_key")], caller_conductor_session)
            _insert_row(tx, "alloc_holds", data)
            if "blockers" in fields and fields["blockers"] is not UNSET:
                for blocker in fields["blockers"] or ():
                    _insert_row(tx, "alloc_hold_blockers",
                                {"hold_id": data["hold_id"], "blocker_program": canonical_program(blocker)})
        return data

    def set_hold(self, *, hold_id, row=None, expected_version=UNSET, now=None,
                 updated_by: str = "allocator", caller_conductor_session=None, **fields):
        """Version-CAS update of one hold row."""
        at = _at(fields.get("now", now))
        data = _table_content("alloc_holds", row, fields)
        data.pop("version", None)
        key = hold_id or data.pop("hold_id", None)
        if not key:
            raise ValueError("set_hold needs a hold_id")
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                hrow = tx.execute("SELECT program, queue_key FROM alloc_holds WHERE hold_id=?", (key,)).fetchone()
                self._check_conductor_programs(
                    tx, [hrow["program"] if hrow else None, data.get("program"),
                         hrow["queue_key"] if hrow else None], caller_conductor_session)
            _update_row(tx, "alloc_holds", {"hold_id": key}, data, expected_version)
        return data

    def lift_hold(self, *, hold_id, reason: str = "", now=None, updated_by: str = "manager",
                  expected_version=UNSET, caller_conductor_session=None):
        """Release one hold by hand; → the stored row mapping."""
        at = _at(now)
        with self.store.write("alloc") as tx:
            row = tx.execute("SELECT * FROM alloc_holds WHERE hold_id=?", (hold_id,)).fetchone()
            if row is None:
                raise ConflictError("unknown_hold")
            if expected_version is not UNSET and row["version"] != expected_version:
                raise ConflictError("stale_hold_version")
            if caller_conductor_session:
                programs = [row["program"]]
                if row["program"] is None:
                    qrow = tx.execute("SELECT program FROM alloc_queue WHERE queue_key=?",
                                      (row["queue_key"],)).fetchone()
                    programs.append(qrow["program"] if qrow else None)
                self._check_conductor_programs(tx, programs, caller_conductor_session)
            tx.execute("UPDATE alloc_holds SET state='lifted', released_at=?, released_by=?, reason_text=?, "
                       "version=version+1, updated_at=?, updated_by=? WHERE hold_id=?",
                       (at, updated_by, reason or row["reason_text"], at, updated_by, hold_id))
            return _row_dict(tx.execute("SELECT * FROM alloc_holds WHERE hold_id=?", (hold_id,)).fetchone())

    def create_spike(self, *, row=None, now=None, updated_by: str = "allocator", programs=(), families=(),
                     caller_conductor_session=None, **fields):
        """Insert one step-4 spike with its explicit programs/families."""
        at = _at(fields.get("now", now))
        data = _content(row, fields)
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        data.setdefault("version", 1)
        spike_id = data["spike_id"]
        with self.store.write("alloc") as tx:
            self._check_conductor_programs(tx, list(programs or ()), caller_conductor_session)
            _insert_row(tx, "alloc_spikes", data)
            for program in programs or ():
                _insert_row(tx, "alloc_spike_programs",
                            {"spike_id": spike_id, "program": canonical_program(program)})
            for family in families or ():
                _insert_row(tx, "alloc_spike_families", {"spike_id": spike_id, "family": family})
        return data

    def set_spike(self, *, spike_id=None, row=None, expected_version=UNSET, now=None,
                  updated_by: str = "allocator", caller_conductor_session=None, **fields):
        """Version-CAS update of one spike row."""
        at = _at(fields.get("now", now))
        data = _content(row, fields)
        data.pop("version", None)
        key = spike_id or data.pop("spike_id", None)
        if not key:
            raise ValueError("set_spike needs a spike_id")
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                covered = [r["program"] for r in tx.execute(
                    "SELECT program FROM alloc_spike_programs WHERE spike_id=?", (key,)).fetchall()]
                self._check_conductor_programs(tx, covered, caller_conductor_session)
            _update_row(tx, "alloc_spikes", {"spike_id": key}, data, expected_version)
        return data

    def create_ladder(self, *, row=None, rungs=(), now=None, updated_by: str = "allocator",
                      caller_conductor_session=None, **fields):
        """Insert one step-4 ladder and its ordered rungs."""
        at = _at(fields.get("now", now))
        data = _table_content("alloc_ladders", row, fields)
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        data.setdefault("version", 1)
        with self.store.write("alloc") as tx:
            if data.get("scope_kind") == "program" and caller_conductor_session:
                self._check_conductor_programs(tx, [data.get("scope_key")], caller_conductor_session)
            _insert_row(tx, "alloc_ladders", data)
            for rung in rungs or ():
                _insert_row(tx, "alloc_ladder_rungs", rung.to_row() if isinstance(rung, LadderRung) else dict(rung))
        return data

    def set_ladder(self, *, ladder_id, row=None, expected_version=UNSET, now=None,
                   updated_by: str = "allocator", caller_conductor_session=None, **fields):
        """Version-CAS update of one ladder header."""
        at = _at(fields.get("now", now))
        data = _table_content("alloc_ladders", row, fields)
        data.pop("version", None)
        key = ladder_id or data.pop("ladder_id", None)
        if not key:
            raise ValueError("set_ladder needs a ladder_id")
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                existing = tx.execute("SELECT scope_kind, scope_key FROM alloc_ladders WHERE ladder_id=?",
                                      (key,)).fetchone()
                if (existing is not None and existing["scope_kind"] == "program") or \
                        data.get("scope_kind") == "program":
                    self._check_conductor_programs(
                        tx, [existing["scope_key"] if existing else None, data.get("scope_key")],
                        caller_conductor_session)
            _update_row(tx, "alloc_ladders", {"ladder_id": key}, data, expected_version)
        return data

    def set_ladder_rungs(self, *, ladder_id, rungs, expected_version=UNSET, now=None,
                         updated_by: str = "allocator", caller_conductor_session=None):
        """Replace one ladder's rungs under version CAS."""
        at = _at(now)
        with self.store.write("alloc") as tx:
            row = tx.execute("SELECT version, scope_kind, scope_key FROM alloc_ladders WHERE ladder_id=?",
                             (ladder_id,)).fetchone()
            if row is None:
                raise ConflictError("unknown_ladder")
            if expected_version is not UNSET and row["version"] != expected_version:
                raise ConflictError("stale_ladder_version")
            if caller_conductor_session and row["scope_kind"] == "program":
                self._check_conductor_programs(tx, [row["scope_key"]], caller_conductor_session)
            tx.execute("DELETE FROM alloc_ladder_rungs WHERE ladder_id=?", (ladder_id,))
            for rung in rungs or ():
                _insert_row(tx, "alloc_ladder_rungs", rung.to_row() if isinstance(rung, LadderRung) else dict(rung))
            tx.execute("UPDATE alloc_ladders SET version=version+1, updated_at=?, updated_by=? "
                       "WHERE ladder_id=?", (at, updated_by, ladder_id))
        return {"ladder_id": ladder_id, "rungs": len(list(rungs or ()))}

    def remove_ladder(self, *, ladder_id, expected_version=UNSET, now=None, caller_conductor_session=None):
        """Delete one ladder and its rungs under version CAS."""
        _at(now)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                row = tx.execute("SELECT scope_kind, scope_key FROM alloc_ladders WHERE ladder_id=?",
                                 (ladder_id,)).fetchone()
                if row is not None and row["scope_kind"] == "program":
                    self._check_conductor_programs(tx, [row["scope_key"]], caller_conductor_session)
            sql = "DELETE FROM alloc_ladders WHERE ladder_id=?"
            args = [ladder_id]
            if expected_version is not UNSET:
                sql += " AND version=?"
                args.append(expected_version)
            if tx.execute(sql, tuple(args)).rowcount != 1:
                raise ConflictError("alloc_ladders: stale version or missing row")
        return 1
