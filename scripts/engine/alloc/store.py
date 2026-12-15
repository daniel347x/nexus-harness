"""Whole-row allocator codecs, versioned writes and the one-time legacy cutover.

Steady-state reads never initialize a schema or inspect a Workflowy note or state file. Every extended write passes a
write-admission gate (``imported_w6_at``) and the caller-scoped generation witnesses live inside the same
``BEGIN IMMEDIATE`` transaction that writes the rows.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from pathlib import Path
import re
import time

from ..store import Store, StoreError
from .models import (ActuationRecord, AllocatorReport, ArtifactRecord, Cap, ConstraintRef, ConstraintRefKind,
                     DirectiveRecord, DirectiveSeat, HoldRecord, LadderRecord, LadderRung, Lookback, NoticeRecord,
                     PriceCell, PriceRun, QueueEntry, SpikeRecord, VariableRef, VariableRefKind, cap_limit_amount,
                     format_lookback, parse_cap, parse_lookback)
from .schema import (ALLOC_CORE_TABLES, ALLOC_TABLES, JSON_COLUMNS, KEY_COLUMNS, SCHEMA_NAME, TABLE_COLUMNS,
                     VERSIONED_TABLES, ensure, missing_tables, present, present_core, present_extended)

UNSET = object()
STATES = frozenset(("active", "paused", "stopped", "halted"))
SOURCES = frozenset(("allocator_loop", "allocator_seat", "manager", "dan", "seed"))
QUEUE_CLASSES = frozenset({"critical", "important", "background"})
QUEUE_CARES = frozenset({"strict", "careful", "flexible", "open"})
FAMILIES = frozenset(("claude", "chatgpt", "grok", "kimi", "glm", "go", "ollama", "cmdcode",
                      "opendesign", "neon", "openrouter"))
JSON_FIELDS = frozenset(("closed_families", "role_seats", "extra_seats", "hard_accounts",
                         "closed_routes", "watch_accounts"))
LOOK_COLUMNS = ("scope", "hard_accounts", "closed_routes", "watch_accounts", "look_at", "version")
VERB_POLICY_STATE = {"run": "active", "pause": "paused", "halt": "halted", "stop": "halted"}
# The inverse of VERB_POLICY_STATE for a policy change made by state: a "paused" program is steered with verb
# "pause", not with the default "run".
POLICY_STATE_VERB = {"active": "run", "paused": "pause", "halted": "halt", "stopped": "stop"}
SPEND_OVERLAP_SECONDS = 7200
PRUNE_DIRECTIVE_SECONDS = 90 * 86400
PRUNE_ACTUATION_SECONDS = 90 * 86400
PRUNE_PRICE_SECONDS = 30 * 86400
PRUNE_NOTICE_SECONDS = 30 * 86400
PRUNE_PRICE_CELL_LIMIT_SECONDS = 90 * 86400
ARTIFACT_ROOT = ("opencode-companion", "allocator")


class ConflictError(StoreError):
    """The caller's observed version or idempotency key is stale; no update or event was committed."""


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


def _scope(value):
    return "*" if value == "*" else "program:" + canonical_program(value)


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


def _routes(value):
    if not isinstance(value, dict) or any(not isinstance(k, str) or not k.strip() for k in value):
        raise ValueError("closed_routes must be an account mapping")
    # Reasons are bounded atomic JSON supplied by the look owner, not SQL selection fields.
    json.dumps(value, allow_nan=False)
    return value


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _decode(row):
    if row is None:
        return None
    out = dict(row)
    try:
        for key in JSON_FIELDS & out.keys():
            out[key] = json.loads(out[key])
        if "program" in out:
            canonical_program(out["program"])
            if out["state"] not in STATES or out["source"] not in SOURCES:
                raise ValueError("unknown policy enum")
            _strings(out["closed_families"], "closed_families", allowed=FAMILIES)
            _seats(out["role_seats"])
            _strings(out["extra_seats"], "extra_seats")
        else:
            _scope(out["scope"])
            _strings(out["hard_accounts"], "hard_accounts")
            _strings(out["watch_accounts"], "watch_accounts")
            _routes(out["closed_routes"])
            # W1-F2 readers see exactly the six columns they were built against; the extended generation is read
            # through the raw-row helpers below, never leaked into this dict.
            out = {key: out[key] for key in LOOK_COLUMNS}
    except (ValueError, TypeError, KeyError) as error:
        raise CoverageError(f"invalid allocator row: {error}") from error
    return out


def read_policy(store, program):
    """Read an existing whole policy row without initializing storage."""
    if not present(store):
        return None
    rows = store.read("SELECT * FROM alloc_program_policy WHERE program=?", (canonical_program(program),))
    return _decode(rows[0]) if rows else None


def read_look(store, program):
    """Read the global and optional program look, with no schema admission."""
    if not present(store):
        return None, None
    scopes = ("*", "program:" + canonical_program(program)) if program else ("*",)
    decoded = [_decode(r) for r in store.read(
        f"SELECT * FROM alloc_look_state WHERE scope IN ({','.join('?' for _ in scopes)})", scopes)]
    found = {row["scope"]: row for row in decoded}
    return found.get("*"), found.get(scopes[1]) if len(scopes) > 1 else None


# @beacon[
#   id=engine-alloc@preview_policy,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Validate and merge one caller-input policy delta on the supplied read-only store with version CAS and no transaction or schema initialization; the writer uses this same rule inside its locked transaction.,
# ]
def preview_policy(store, program, *, state=UNSET, closed_families=UNSET, add_closed=(), remove_closed=(),
                   role_seats=UNSET, set_seats=None, extra_seats=UNSET, add_extra=(), lines_cap=UNSET,
                   line_summary=UNSET, source, updated_by, expect_version=None, now=None):
    """Validate one policy change and compute the row a write would store, with ZERO writes (the ``--dry-run`` path).

    The ONE merge rule, shared with the writer: the exact validation, the ``expect_version`` ``ConflictError`` and the
    merged next row (``version + 1``) over the admitted store. It opens no transaction and runs no schema ``ensure``, so
    a read-only ``Store.reader()`` answers a preview. → (the stored row before, ``None`` for a program with no policy;
    the row a write would store).
    """
    program = canonical_program(program)
    if source not in SOURCES:
        raise ValueError(f"unknown policy source: {source}")
    if not isinstance(updated_by, str) or not updated_by.strip():
        raise ValueError("updated_by must name the writer")
    at = _number(time.time() if now is None else now, "now")
    added = _strings(add_closed, "add_closed", allowed=FAMILIES)
    removed = _strings(remove_closed, "remove_closed", allowed=FAMILIES)
    old = read_policy(store, program)
    version = old["version"] if old else 0
    if expect_version is not None and expect_version != version:
        raise ConflictError(f"{program}: expected version {expect_version}, found {version}")
    row = dict(old or {"program": program, "state": "active", "closed_families": [], "role_seats": {},
                       "extra_seats": [], "lines_cap": None, "line_summary": None})
    for key, value in (("state", state), ("closed_families", closed_families), ("role_seats", role_seats),
                       ("extra_seats", extra_seats), ("lines_cap", lines_cap), ("line_summary", line_summary)):
        if value is not UNSET:
            row[key] = value
    if row["state"] not in STATES:
        raise ValueError(f"unknown policy state: {row['state']}")
    row["closed_families"] = sorted((set(_strings(row["closed_families"], "closed_families",
                                                 allowed=FAMILIES)) | set(added)) - set(removed))
    row["role_seats"] = _seats({**_seats(row["role_seats"]), **_seats(set_seats or {})})
    row["extra_seats"] = sorted(set(_strings(row["extra_seats"], "extra_seats"))
                                | set(_strings(add_extra, "add_extra")))
    cap = row["lines_cap"]
    if cap is not None and (not isinstance(cap, int) or isinstance(cap, bool) or cap < 0):
        raise ValueError("lines_cap must be a nonnegative integer or null")
    if row["line_summary"] is not None and not isinstance(row["line_summary"], str):
        raise ValueError("line_summary must be text or null")
    row.update(source=source, updated_by=updated_by, updated_at=at, version=version + 1)
    return old, row


def _at(now=None):
    return _number(time.time() if now is None else now, "now")


def _row_dict(row):
    return dict(row) if row is not None else None


def _admitted(store):
    """Whether extended ``alloc_*`` writes are open: all 17 tables and a non-null ``imported_w6_at``."""
    if not present_extended(store):
        return False
    rows = store.read("SELECT imported_w6_at FROM alloc_look_state WHERE scope='*'")
    return bool(rows) and rows[0]["imported_w6_at"] is not None


def _require_admitted(store):
    if not _admitted(store):
        raise CoverageError("w6_cutover_import_required")


_ALL_COLUMNS = frozenset(name for columns in TABLE_COLUMNS.values() for name in columns)


def _content(row, fields):
    """Merge an optional row mapping with flat keyword fields, keeping only real table columns."""
    data = dict(row or {})
    for key, value in fields.items():
        if value is not UNSET and key in _ALL_COLUMNS:
            data[key] = value
    return data


def _table_content(table, row, fields):
    """Merge a record-oriented row (decoded ``*_json`` helpers included) with flat fields for ONE table.

    A record-oriented caller supplies both ``x_json`` and its decoded ``x``; the decoded value wins so the
    writer re-encodes it, exactly as it does for a flat ``x=`` keyword.
    """
    allowed = TABLE_COLUMNS.get(table, ())
    json_columns = JSON_COLUMNS.get(table, ())

    def pick(source, key):
        if key in json_columns and key.removesuffix("_json") in source:
            return source[key.removesuffix("_json")]
        return source[key]

    data = {key: pick(source, key) for key, source in ((k, row) for k in (row or {})) if key in allowed}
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
        row[column] = _dump(value) if column in json_columns else value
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


def _policy_extras(*, state=UNSET, closed_families=UNSET, add_closed=(), remove_closed=(), role_seats=UNSET,
                   set_seats=None, extra_seats=UNSET, add_extra=(), lines_cap=UNSET, line_summary=UNSET):
    """The normalized policy deltas one commit applies, as the idempotency payload's own ``policy`` block.

    An omitted delta keeps its presence flag at 0 so an identical retry hashes identically; a supplied one is
    normalized through the same codecs the write uses, so two spellings of one change hash the same and a different
    change under the same message key cannot.
    """
    if state is not UNSET and state not in STATES:
        raise ValueError(f"unknown policy state: {state}")
    return {
        "has_state": 0 if state is UNSET else 1,
        "state": None if state is UNSET else state,
        "has_closed_families": 0 if closed_families is UNSET else 1,
        "closed_families": (None if closed_families is UNSET
                            else _strings(closed_families, "closed_families", allowed=FAMILIES)),
        "add_closed": _strings(add_closed, "add_closed", allowed=FAMILIES),
        "remove_closed": _strings(remove_closed, "remove_closed", allowed=FAMILIES),
        "has_role_seats": 0 if role_seats is UNSET else 1,
        "role_seats": None if role_seats is UNSET else _seats(role_seats),
        "set_seats": None if set_seats is None else _seats(set_seats),
        "has_extra_seats": 0 if extra_seats is UNSET else 1,
        "extra_seats": None if extra_seats is UNSET else _strings(extra_seats, "extra_seats"),
        "add_extra": _strings(add_extra, "add_extra"),
        "has_lines_cap": 0 if lines_cap is UNSET else 1,
        "lines_cap": None if lines_cap is UNSET else lines_cap,
        "has_line_summary": 0 if line_summary is UNSET else 1,
        "line_summary": None if line_summary is UNSET else line_summary,
    }


def _directive_payload(program, record: DirectiveRecord, seats, policy_extras=None) -> str:
    """Hash only caller inputs, never an effective policy read or an automatically rendered body."""
    payload = {
        "program": program,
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
    }
    if policy_extras is not None:
        # The policy deltas the same commit applies: a differing delta under the same message key is not a retry.
        payload["policy"] = dict(policy_extras)
    return hashlib.sha256(_dump(payload).encode("utf-8")).hexdigest()


def _commit_tuple(tx, program, directive_id, actuation_id, message_id):
    """The committed four records, re-read inside the transaction so a retry returns identical values."""
    policy = tx.execute("SELECT * FROM alloc_program_policy WHERE program=?", (program,)).fetchone()
    directive = tx.execute("SELECT * FROM alloc_directives WHERE directive_id=?", (directive_id,)).fetchone()
    actuation = tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?", (actuation_id,)).fetchone()
    message = None
    if message_id is not None:
        message = tx.execute("SELECT * FROM msg_messages WHERE id=?", (int(message_id),)).fetchone()
    return (_decode(policy), _row_dict(directive), _row_dict(actuation), _row_dict(message))


def _owner_witness():
    """The calling process's own identity, recorded before an external spawn."""
    from proc_witness import proc_witness

    witness = proc_witness(os.getpid()) or {}
    return {"owner_pid": os.getpid(), "owner_start_ticks": witness.get("start_ticks"),
            "owner_boot_id": witness.get("boot_id") or ""}


def _witness_alive(record, *, label: str = "process"):
    """Whether a recorded witness still names the same live process; an unusable non-null one fails closed.

    A witness with no pid is simply not alive (the unwitnessed spawn window routes to its explicit override); a
    non-null pid whose record cannot be compared at all is the corrupt case and raises ``CoverageError`` instead of
    being read as dead.
    """
    from proc_witness import witness_matches

    if not isinstance(record, Mapping) or record.get("pid") is None:
        return False
    matched = witness_matches(record)
    if matched is None:
        raise CoverageError(f"corrupt_{label}_witness")
    return bool(matched)


def _process_group_alive(pgid, boot):
    """Delegate process-group liveness to the shared owner, preserving the allocator's coverage errors."""
    from proc_witness import process_group_alive
    try:
        return process_group_alive(pgid, boot)
    except OSError as error:
        raise CoverageError(str(error)) from error


def _artifact_root() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state).joinpath(*ARTIFACT_ROOT)


# @beacon[
#   id=engine-alloc@Allocator,
#   slice_labels=opc-allocator,opc-mail,opc-engine,
#   kind=ast,
#   comment=Own allocator policy, look, queue, hold, spike, ladder, directive, actuation, price, artifact and notice writes with codecs and version CAS, enforcing declared queue class and care (refusing missing values and 'ordinary') with no retired engine_events writes on kept queue/hold/spike/ladder mutators. The writer-only ensure_schema initializes the 17-table generation; File and memory factories keep engine storage opening inside this package, separate from callers' operational SQLite journals. Readers never initialize schema or scrape legacy records.,
# ]
class Allocator:
    """The sole writer of allocator policy and observed look closures."""

    def __init__(self, store, *, mail=None):
        self.store = store
        self.mail = mail
        ensure(store)

    def ensure_schema(self):
        """Idempotently apply the writer-only allocator schema; → this writer."""
        ensure(self.store)
        return self

    @classmethod
    @contextmanager
    def open(cls, path=None):
        """Own one file writer's lifetime without exposing an engine file opener to a caller's journal code."""
        with Store.open(path) as store:
            yield cls(store)

    @classmethod
    def memory(cls):
        """The same writer over the Store's in-memory adapter, for isolated tests."""
        return cls(Store.memory())

    # ------------------------------------------------------------------ policy and look (W1-F2)

    def set_policy(self, program, *, state=UNSET, closed_families=UNSET, add_closed=(), remove_closed=(),
                   role_seats=UNSET, set_seats=None, extra_seats=UNSET, add_extra=(), lines_cap=UNSET,
                   line_summary=UNSET, source, updated_by, expect_version=None, now=None):
        """Write one policy change in its own ``alloc`` transaction; → the stored row."""
        with self.store.write("alloc") as tx:
            return self._apply_policy_in_tx(
                tx, program, state=state, closed_families=closed_families, add_closed=add_closed,
                remove_closed=remove_closed, role_seats=role_seats, set_seats=set_seats,
                extra_seats=extra_seats, add_extra=add_extra, lines_cap=lines_cap,
                line_summary=line_summary, source=source, updated_by=updated_by,
                expect_version=expect_version, now=now)

    def _apply_policy_in_tx(self, tx, program, *, state=UNSET, closed_families=UNSET, add_closed=(),
                            remove_closed=(), role_seats=UNSET, set_seats=None, extra_seats=UNSET,
                            add_extra=(), lines_cap=UNSET, line_summary=UNSET, source, updated_by,
                            expect_version=None, now=None):
        """Merge via the shared preview rule inside the caller's locked transaction, then write and journal."""
        old, row = preview_policy(
            self.store, program, state=state, closed_families=closed_families, add_closed=add_closed,
            remove_closed=remove_closed, role_seats=role_seats, set_seats=set_seats, extra_seats=extra_seats,
            add_extra=add_extra, lines_cap=lines_cap, line_summary=line_summary, source=source,
            updated_by=updated_by, expect_version=expect_version, now=now)
        program = row["program"]
        keys = tuple(row)
        values = tuple(_dump(row[k]) if k in JSON_FIELDS else row[k] for k in keys)
        if old:
            changed = tx.execute("UPDATE alloc_program_policy SET "
                + ",".join(f"{k}=?" for k in keys if k != "program")
                + " WHERE program=? AND version=?",
                tuple(v for k, v in zip(keys, values) if k != "program") + (program, old["version"])).rowcount
            if changed != 1:
                raise ConflictError(f"{program}: policy changed before update")
        else:
            tx.execute(f"INSERT INTO alloc_program_policy ({','.join(keys)}) "
                       f"VALUES ({','.join('?' for _ in keys)})", values)
        tx.event("alloc.policy_changed", at=row["updated_at"], program=program, subject=program, before=old, policy=row,
                 module="alloc")
        return row

    # @beacon[
    #   id=engine-alloc@record_look,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Write one look's global or per-program closures (hard_accounts, closed_routes, watch_accounts, look_at) into alloc_look_state with version CAS and an alloc.look_recorded event; never advances spend_cursor_at.,
    # ]
    def record_look(self, scope, *, hard_accounts, closed_routes, watch_accounts, look_at, expect_version=None):
        """Write one look's closure row with version CAS and an event receipt; never touches the spend cursor."""
        scope = _scope(scope)
        fields = {"hard_accounts": _strings(hard_accounts, "hard_accounts"),
                  "closed_routes": _routes(closed_routes),
                  "watch_accounts": _strings(watch_accounts, "watch_accounts"),
                  "look_at": _number(look_at, "look_at")}
        with self.store.write("alloc") as tx:
            rows = self.store.read("SELECT * FROM alloc_look_state WHERE scope=?", (scope,))
            old = _decode(rows[0]) if rows else None
            version = old["version"] if old else 0
            if expect_version is not None and expect_version != version:
                raise ConflictError(f"{scope}: expected version {expect_version}, found {version}")
            row = {"scope": scope, **fields, "version": version + 1}
            tx.execute("INSERT INTO alloc_look_state "
                       "(scope,hard_accounts,closed_routes,watch_accounts,look_at,version) VALUES (?,?,?,?,?,?) "
                       "ON CONFLICT(scope) DO UPDATE SET hard_accounts=excluded.hard_accounts, "
                       "closed_routes=excluded.closed_routes, watch_accounts=excluded.watch_accounts, "
                       "look_at=excluded.look_at, version=excluded.version",
                       (scope, _dump(fields["hard_accounts"]), _dump(fields["closed_routes"]),
                        _dump(fields["watch_accounts"]), fields["look_at"], version + 1))
            tx.event("alloc.look_recorded", at=fields["look_at"], subject=scope,
                     program=scope.removeprefix("program:") if scope != "*" else None, look=row)
        return row

    # ------------------------------------------------------------------ the outbox commit

    # @beacon[
    #   id=engine-alloc@commit_directive_and_notify,
    #   slice_labels=opc-allocator,opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Commit policy first then its canonical effective directive and seat rungs, optional in-transaction compose_steer, Mail message and actuation in ONE literal ("alloc", "msg") transaction. Pure caller-input policy_extras hashing makes retries stable after intervening policy edits; idempotency precedes all C15 witnesses and the Conductor tenure fence. Explicit empty bodies still fail inside Mail.send and every failure rolls back the five tables together.,
    # ]
    def commit_directive_and_notify(self, *, program, directive: DirectiveRecord = DirectiveRecord(),
                                    seats: tuple[DirectiveSeat, ...] = (),
                                    actuation: ActuationRecord = ActuationRecord(),
                                    directive_id=None, actuation_id=None, look_id=None, slot=None, verb=None,
                                    lines=UNSET, has_lines=UNSET, message_body: str | None = None, message_key: str = "",
                                    source: str = "allocator_loop", updated_by: str = "allocator", now=None,
                                    kind: str = "steer", when: str = "now", sender: str = "role:allocator",
                                    sender_actor: str = "allocator", sender_class: str = "standing_role",
                                    author_kind: str = "agent_steer", authority: str = "system",
                                    policy_kinds=(), state=UNSET, closed_families=UNSET, add_closed=(),
                                    remove_closed=(), role_seats=UNSET, set_seats=None, extra_seats=UNSET,
                                    add_extra=(), lines_cap=UNSET, line_summary=UNSET,
                                    expected_policy_version=UNSET, expected_directive_id=UNSET,
                                    expected_queue_version=UNSET, expected_hold_id=UNSET,
                                    expected_hold_version=UNSET, expected_ladders_revision=UNSET,
                                    expected_budget_revision=UNSET, expect_policy_version=UNSET,
                                    caller_conductor_session=None, mail=None):
        """Commit a pure-input delta and its effective steer atomically; render an omitted body only after the merge."""
        _require_admitted(self.store)
        prog = canonical_program(program)
        at = _at(now)
        record = directive if isinstance(directive, DirectiveRecord) else DirectiveRecord(**dict(directive))
        act = actuation if isinstance(actuation, ActuationRecord) else ActuationRecord(**dict(actuation))
        if directive_id:
            record = replace(record, directive_id=directive_id)
        if look_id:
            record = replace(record, look_id=look_id)
        if verb is not None and verb is not UNSET:
            record = replace(record, verb=verb)
        if lines is not UNSET:
            record = replace(record, lines=int(lines), has_lines=1)
        if has_lines is not UNSET:
            record = replace(record, has_lines=1 if has_lines else 0,
                             lines=(int(lines) if lines not in (UNSET, None) else record.lines)
                             if has_lines else None)
        if record.verb not in VERB_POLICY_STATE:
            raise ValueError(f"unknown directive verb: {record.verb!r}")
        if act.actuation_id and not actuation_id:
            actuation_id = act.actuation_id
        if not record.directive_id:
            record = replace(record, directive_id=f"directive:{prog}:{at}")
        if not actuation_id:
            actuation_id = f"actuation:{prog}:{at}"
        look = record.look_id or act.look_id or f"look:{at}"
        slot = int(act.slot if slot is None else slot)
        seat_records = tuple(seats or ())
        policy_extras = _policy_extras(state=state, closed_families=closed_families, add_closed=add_closed,
                                       remove_closed=remove_closed, role_seats=role_seats, set_seats=set_seats,
                                       extra_seats=extra_seats, add_extra=add_extra, lines_cap=lines_cap,
                                       line_summary=line_summary)
        # These remain caller inputs, including omission. Never hash an effective policy or compose_steer's output.
        policy_extras.update(message_body=message_body, look_id=record.look_id or act.look_id, slot=slot,
                             has_expected_policy_version=int(expected_policy_version is not UNSET
                                                             or expect_policy_version is not UNSET),
                             expected_policy_version=(expected_policy_version
                                                      if expected_policy_version is not UNSET
                                                      else expect_policy_version
                                                      if expect_policy_version is not UNSET else None))
        payload_sha256 = _directive_payload(prog, record, seat_records, policy_extras=policy_extras)

        mail_obj = mail if mail is not None else self.mail
        if mail_obj is None:
            from ..msg import Mail

            Mail.ensure(self.store)
            mail_obj = Mail(self.store)
        mail_obj.require_live()

        with self.store.write(("alloc", "msg")) as tx:
            existing_d = tx.execute("SELECT * FROM alloc_directives WHERE directive_id=?",
                                    (record.directive_id,)).fetchone()
            existing_a = tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                    (actuation_id,)).fetchone()
            if existing_d is not None or existing_a is not None:
                if (existing_d is None or existing_a is None
                        or existing_d["payload_sha256"] != payload_sha256
                        or existing_a["directive_id"] != existing_d["directive_id"]
                        or existing_d["program"] != prog):
                    raise ConflictError("idempotency_key_conflict")
                return _commit_tuple(tx, prog, existing_d["directive_id"], existing_a["actuation_id"],
                                     existing_a["message_id"])

            policy_row = tx.execute("SELECT * FROM alloc_program_policy WHERE program=?", (prog,)).fetchone()
            current_policy_version = policy_row["version"] if policy_row else 0
            if expect_policy_version is not UNSET and expected_policy_version is UNSET:
                expected_policy_version = expect_policy_version
            if expected_policy_version is not UNSET and expected_policy_version != current_policy_version:
                raise ConflictError("stale_policy_version")
            effective = tx.execute("SELECT directive_id FROM alloc_directives WHERE program=? AND "
                                   "disposition='effective'", (prog,)).fetchone()
            current_directive_id = effective["directive_id"] if effective else None
            if expected_directive_id is not UNSET and expected_directive_id != current_directive_id:
                raise ConflictError("superseded_directive")
            queue_row = tx.execute("SELECT queue_key, version FROM alloc_queue WHERE program=?", (prog,)).fetchone()
            current_queue_version = queue_row["version"] if queue_row else 0
            if expected_queue_version is not UNSET and expected_queue_version != current_queue_version:
                raise ConflictError("stale_queue_version")
            queue_key = queue_row["queue_key"] if queue_row else prog
            active_hold = tx.execute("SELECT hold_id, version FROM alloc_holds WHERE queue_key=? AND state='active'",
                                     (queue_key,)).fetchone()
            if expected_hold_id is not UNSET:
                if expected_hold_id is None:
                    if active_hold is not None:
                        raise ConflictError("stale_hold_absent_now_active")
                elif active_hold is None or active_hold["hold_id"] != expected_hold_id:
                    raise ConflictError("stale_hold_version")
            if expected_hold_version is not UNSET and (
                    active_hold is None or active_hold["version"] != expected_hold_version):
                raise ConflictError("stale_hold_version")
            look_row = tx.execute("SELECT ladders_revision, budget_revision FROM alloc_look_state "
                                  "WHERE scope='*'").fetchone()
            if expected_ladders_revision is not UNSET and (
                    look_row is None or look_row["ladders_revision"] != expected_ladders_revision):
                raise ConflictError("stale_ladders_or_budget_revision")
            if expected_budget_revision is not UNSET and (
                    look_row is None or look_row["budget_revision"] != expected_budget_revision):
                raise ConflictError("stale_ladders_or_budget_revision")
            if caller_conductor_session is not None:
                self._require_live_conductor(tx, prog, caller_conductor_session)

            # The locked policy is the authority for every effective value recorded or rendered below.
            policy_state = VERB_POLICY_STATE[record.verb] if state is UNSET else state
            policy_closed = (list(record.closed_families) if record.has_closed_families
                             else UNSET) if closed_families is UNSET else closed_families
            policy_lines = (record.lines if record.has_lines else UNSET) if lines_cap is UNSET else lines_cap
            policy = self._apply_policy_in_tx(
                tx, prog, state=policy_state, closed_families=policy_closed, add_closed=add_closed,
                remove_closed=remove_closed, role_seats=role_seats, set_seats=set_seats,
                extra_seats=extra_seats, add_extra=add_extra, lines_cap=policy_lines,
                line_summary=line_summary, source=(source if source in SOURCES else "allocator_loop"),
                updated_by=updated_by or "allocator", now=at)
            has_closed = bool(record.has_closed_families or closed_families is not UNSET
                              or add_closed or remove_closed)
            has_effective_lines = bool(record.has_lines or (
                isinstance(lines_cap, int) and not isinstance(lines_cap, bool)))
            effective_record = replace(
                record, program=prog, has_closed_families=int(has_closed),
                closed_families=tuple(policy["closed_families"]) if has_closed else (),
                has_lines=int(has_effective_lines), lines=policy["lines_cap"] if has_effective_lines else None,
                has_seats=int(bool(record.has_seats or seat_records)))
            if message_body is None:
                from . import render as alloc_render

                effective_body = alloc_render.compose_steer(effective_record, seats=seat_records)
            else:
                effective_body = message_body

            # Only an effective directive supersedes the program's current one; a proposal leaves it standing.
            new_disposition = "effective" if record.disposition == "effective" else record.disposition
            if current_directive_id is not None and new_disposition == "effective":
                tx.execute("UPDATE alloc_directives SET disposition='superseded' WHERE directive_id=?",
                           (current_directive_id,))
            directive_row = {"directive_id": record.directive_id, "payload_sha256": payload_sha256,
                             "look_id": look, "program": prog, "verb": record.verb,
                             "disposition": new_disposition,
                             "supersedes_directive_id": current_directive_id if new_disposition == "effective" else None,
                             "has_lines": effective_record.has_lines,
                             "lines": effective_record.lines,
                             "lines_held_by_dan": int(bool(record.lines_held_by_dan)),
                             "has_audit_level": int(bool(record.has_audit_level)),
                             "audit_level": record.audit_level if record.has_audit_level else None,
                             "has_seats": effective_record.has_seats,
                             "has_closed_families": effective_record.has_closed_families,
                             "closed_families_json": list(effective_record.closed_families),
                             "has_wait": int(bool(record.has_wait)),
                             "wait_until": record.wait_until if record.has_wait else None,
                             "wait_reason": record.wait_reason, "wait_account": record.wait_account,
                             "why": record.why, "rendered_text": effective_body,
                             "created_at": record.created_at or at, "created_by": record.created_by or updated_by}
            _insert_row(tx, "alloc_directives", directive_row)
            for seat in seat_records:
                _insert_row(tx, "alloc_directive_seats",
                            {"directive_id": record.directive_id, "role_or_ladder": seat.role_or_ladder,
                             "rank_order": int(seat.rank_order), "agent": seat.agent, "account": seat.account,
                             "slot_count": int(seat.slot_count)})
            message = mail_obj.send(
                key=message_key, kind=kind, when=when, sender=sender, recipient=f"program:{prog}", program=prog,
                body=effective_body, authority=authority, sender_actor=sender_actor, sender_class=sender_class,
                author_kind=author_kind, policy_kinds=policy_kinds, wake_landed=False, tx=tx)
            actuation_row = {"actuation_id": actuation_id, "look_id": look, "slot": slot,
                             "kind": act.kind, "subject": act.subject or prog, "mode": act.mode,
                             "submission_state": "sent", "application_state": "policy_committed",
                             "directive_id": record.directive_id, "message_id": str(message["id"]),
                             "policy_version": policy["version"], "at": act.at or at,
                             # The change's own evidence rides the same row: which line and seat moved, the credit
                             # snapshots taken at the change, the decision's place in its sequence and its detail.
                             "line_changed": int(bool(act.line_changed)),
                             "seat_changed": int(bool(act.seat_changed)),
                             "credit_at_change_json": dict(act.credit_at_change or {}),
                             "line_credit_at_change_json": dict(act.line_credit_at_change or {}),
                             "decision_kind": str(act.decision_kind or ""),
                             "decision_sequence": int(act.decision_sequence or 0),
                             "batch_sequence": int(act.batch_sequence or 0),
                             "detail_json": dict(act.detail or {})}
            _insert_row(tx, "alloc_actuations", actuation_row)
            tx.event("alloc.directive_committed", at=at, program=prog, subject=record.directive_id,
                     module="alloc", verb=record.verb, look_id=look)
            tx.event("alloc.actuation_recorded", at=at, program=prog, subject=actuation_id, module="alloc",
                     submission_state="sent", application_state="policy_committed")
            return _commit_tuple(tx, prog, record.directive_id, actuation_id, message["id"])

    # @beacon[
    #   id=engine-alloc@Allocator.set_policy_and_notify,
    #   slice_labels=opc-allocator,opc-mail,opc-engine,
    #   kind=ast,
    #   comment=Commit one allocator policy change and its program message through commit_directive_and_notify (never bypassing directive/actuation recording), mapping a state change to its own verb, recording the closed families and normalized seat rungs it sets and forwarding mail=, and keep the live callers' exact (policy, message) two-tuple return.,
    # ]
    def set_policy_and_notify(self, program, *, message_body: str, message_key: str,
                              kind: str = "steer", when: str = "now",
                              sender: str = "role:allocator", sender_actor: str = "allocator",
                              sender_class: str = "standing_role", author_kind: str = "agent_steer",
                              authority: str = "system", policy_kinds=(),
                              mail=None,
                              state=UNSET, closed_families=UNSET, add_closed=(), remove_closed=(),
                              role_seats=UNSET, set_seats=None, extra_seats=UNSET, add_extra=(),
                              lines_cap=UNSET, line_summary=UNSET,
                              source, updated_by, expect_version=None, now=None) -> tuple[dict, dict]:
        """Write one policy change and enqueue its program message atomically; → (policy row, message row)."""
        at = _at(now)
        prog = canonical_program(program)
        look = f"policy:{message_key}"
        if state is not UNSET and state not in STATES:
            raise ValueError(f"unknown policy state: {state}")
        verb = POLICY_STATE_VERB[state] if state is not UNSET else "run"
        has_lines = 1 if isinstance(lines_cap, int) and not isinstance(lines_cap, bool) else 0
        # The directive carries the whole change it steers: the closed families set and the normalized seat rungs,
        # so the message's own record and the idempotency payload agree with the policy row it commits.
        has_closed = 0 if closed_families is UNSET else 1
        closed = tuple(_strings(closed_families, "closed_families", allowed=FAMILIES)) if has_closed else ()
        seat_rows = []
        chosen = {**(_seats(role_seats) if role_seats is not UNSET else {}),
                  **(_seats(set_seats) if set_seats else {})}
        for role, agent in sorted(chosen.items()):
            seat_rows.append(DirectiveSeat(role_or_ladder=role, rank_order=0, agent=agent, account="",
                                           slot_count=1))
        extras = set(_strings(extra_seats, "extra_seats") if extra_seats is not UNSET else ())
        extras |= set(_strings(add_extra, "add_extra"))
        # Extra seats share one role_or_ladder and take the rank range, so no two rungs collide on the seat key.
        for rank, agent in enumerate(sorted(extras)):
            seat_rows.append(DirectiveSeat(role_or_ladder="extra_seat", rank_order=rank, agent=agent,
                                           account="", slot_count=1))
        has_seats = 1 if (role_seats is not UNSET or set_seats or extra_seats is not UNSET or add_extra) else 0
        directive = DirectiveRecord(directive_id=f"policy-directive:{prog}:{message_key}", look_id=look,
                                    program=prog, verb=verb, disposition="effective", has_lines=has_lines,
                                    lines=lines_cap if has_lines else None, has_closed_families=has_closed,
                                    closed_families=closed, has_seats=has_seats,
                                    why=line_summary if isinstance(line_summary, str) else "",
                                    created_at=at, created_by=updated_by)
        actuation = ActuationRecord(actuation_id=f"policy-actuation:{prog}:{message_key}", look_id=look, slot=0,
                                    kind=kind, subject=prog, mode="live", at=at)
        policy, _directive, _actuation, message = self.commit_directive_and_notify(
            program=prog, directive=directive, seats=tuple(seat_rows), actuation=actuation,
            message_body=message_body, message_key=message_key, kind=kind, when=when, sender=sender,
            sender_actor=sender_actor, sender_class=sender_class, author_kind=author_kind, authority=authority,
            policy_kinds=policy_kinds, source=source, updated_by=updated_by, now=at, mail=mail,
            state=state, closed_families=closed_families, add_closed=add_closed, remove_closed=remove_closed,
            role_seats=role_seats, set_seats=set_seats, extra_seats=extra_seats, add_extra=add_extra,
            lines_cap=lines_cap, line_summary=line_summary,
            expected_policy_version=(UNSET if expect_version is None else expect_version))
        return policy, message

    # ------------------------------------------------------------------ checkpoint, reconcile, prune

    # @beacon[
    #   id=engine-alloc@commit_look_checkpoint,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Commit one look's crash-safe checkpoint in ONE alloc transaction with CAS on the look version: advance spend_cursor_at and spend_seen_json (preserving the two-hour late-priced overlap), record last_look_id, look_at and the loop's login stands and ChatGPT edge anchor, trim each program's window ledger, demand exposure, undo pin and dwell/credit stamps (stand_since, last_steer_at, line_change_at, line_credit_initialized, each written only when the caller supplies it), and register the look's notices and artifacts; record_look itself never advances spend.,
    # ]
    def commit_look_checkpoint(self, *, expected_look_version, look_id, now=None, spend_cursor_at=None,
                               spend_started_at=UNSET, spend_seen=None, next_spend_seen=None,
                               programs=None, notices=(), artifacts=(), updated_by: str = "allocator_loop",
                               look_at=UNSET, login_stands=UNSET, chatgpt_edge_anchor=UNSET,
                               chatgpt_edge_reset_at=UNSET):
        """Commit one look's ledger, noting a stale version before any row changes; → the new global look row."""
        _require_admitted(self.store)
        at = _at(now)
        with self.store.write("alloc") as tx:
            row = tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone()
            if row is None or row["version"] != expected_look_version:
                raise ConflictError("stale_look_version")
            clauses = ["version=?", "last_look_id=?"]
            args = [row["version"] + 1, look_id]
            if look_at is not UNSET and look_at is not None:
                clauses.append("look_at=?")
                args.append(_number(look_at, "look_at"))
            if login_stands is not UNSET:
                clauses.append("login_stands_json=?")
                args.append(_dump({} if login_stands is None else login_stands))
            # The ChatGPT period edge is loop control, not a ledger entry: it commits in this one transaction.
            if chatgpt_edge_anchor is not UNSET:
                clauses.append("chatgpt_edge_anchor=?")
                args.append(None if chatgpt_edge_anchor is None
                            else _number(chatgpt_edge_anchor, "chatgpt_edge_anchor"))
            if chatgpt_edge_reset_at is not UNSET:
                clauses.append("chatgpt_edge_reset_at=?")
                args.append(None if chatgpt_edge_reset_at is None
                            else _number(chatgpt_edge_reset_at, "chatgpt_edge_reset_at"))
            if spend_cursor_at is not None:
                clauses.append("spend_cursor_at=?")
                args.append(_number(spend_cursor_at, "spend_cursor_at"))
            if spend_started_at is not UNSET:
                clauses.append("spend_started_at=?")
                args.append(None if spend_started_at is None else _number(spend_started_at, "spend_started_at"))
            seen = next_spend_seen if next_spend_seen is not None else spend_seen
            if seen is not None:
                if not isinstance(seen, Mapping):
                    raise ValueError("spend_seen must be a call_id → timestamp mapping")
                clauses.append("spend_seen_json=?")
                args.append(_dump({str(k): float(v) for k, v in seen.items()}))
            args.append(row["scope"])
            tx.execute(f"UPDATE alloc_look_state SET {','.join(clauses)} WHERE scope=?", tuple(args))
            for program, entry in (programs or {}).items():
                self._apply_program_ledger(tx, program, entry, at=at, updated_by=updated_by)
            for notice in notices or ():
                self._record_notice_tx(tx, notice, now=at)
            for artifact in artifacts or ():
                data = artifact.to_row() if isinstance(artifact, ArtifactRecord) else _content(None, dict(artifact))
                data.setdefault("created_at", at)
                _insert_row(tx, "alloc_artifacts", data)
            tx.event("alloc.look_checkpoint_committed", at=at, subject=look_id, module="alloc",
                     spend_cursor_at=row["spend_cursor_at"] if spend_cursor_at is None else spend_cursor_at)
            return _row_dict(tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone())

    def _apply_program_ledger(self, tx, program, entry, *, at, updated_by="allocator_loop"):
        entry = entry or {}
        ledger = entry.get("window_ledger", entry.get("window_ledger_json"))
        exposure = entry.get("demand_exposure", entry.get("demand_exposure_json"))
        if program is not None and str(program).strip().startswith("[ap:"):
            row = tx.execute("SELECT queue_key FROM alloc_queue WHERE program=? OR queue_key=?",
                             (canonical_program(program), str(program))).fetchone()
        else:
            row = tx.execute("SELECT queue_key FROM alloc_queue WHERE queue_key=? OR program=?",
                             (str(program), str(program))).fetchone()
        if row is None:
            return
        clauses, args = [], []
        if ledger is not None:
            clauses.append("window_ledger_json=?")
            args.append(_dump(ledger))
        if exposure is not None:
            clauses.append("demand_exposure_json=?")
            args.append(_dump(list(exposure)))
        pinned_until = entry.get("pinned_until", UNSET)
        if pinned_until is not UNSET:
            clauses.append("pinned_until=?")
            args.append(None if pinned_until is None else _number(pinned_until, "pinned_until"))
        pinned_directive = entry.get("pinned_directive_id", UNSET)
        if pinned_directive is not UNSET:
            clauses.append("pinned_directive_id=?")
            args.append(pinned_directive)
        # The program's dwell and credit stamps are part of the same ledger: an omitted key never clears one.
        for column in ("stand_since", "last_steer_at", "line_change_at"):
            value = entry.get(column, UNSET)
            if value is not UNSET:
                clauses.append(f"{column}=?")
                args.append(None if value is None else _number(value, column))
        initialized = entry.get("line_credit_initialized", UNSET)
        if initialized is not UNSET:
            clauses.append("line_credit_initialized=?")
            args.append(1 if initialized else 0)
        if not clauses:
            return
        clauses += ["version=version+1", "updated_at=?", "updated_by=?"]
        args += [at, updated_by, row["queue_key"]]
        tx.execute(f"UPDATE alloc_queue SET {','.join(clauses)} WHERE queue_key=?", tuple(args))

    # @beacon[
    #   id=engine-alloc@reconcile_step,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=One quiet-system pass over indexed local SQLite only: release due 'at' holds, 'sealed' holds whose non-empty blocker set is all sealed and 'resume' holds whose card resumed after the hold, advance pending/late spikes to late/expired, settle delivered/failed steer actuations truthfully (mail_failed keeps the policy enforced and raises the steer_mail_failed notice) and clear sealed-program notices; a no-op until imported_w6_at opens write admission.,
    # ]
    def reconcile_step(self, now=None, *, sealed_programs=(), card_resumes=None, mail_states=None):
        """Advance every quiet-system state machine once; → a small summary of what changed."""
        at = _at(now)
        summary = {"released_holds": 0, "advanced_spikes": 0, "settled_actuations": 0, "cleared_notices": 0}
        if not _admitted(self.store):
            return summary
        sealed = set(sealed_programs or ())
        resumes = dict(card_resumes or {})
        states = dict(mail_states or {})
        with self.store.write("alloc") as tx:
            for hold in tx.execute("SELECT * FROM alloc_holds WHERE state='active'").fetchall():
                release = False
                if hold["release_kind"] == "at":
                    release = hold["release_at"] is not None and at >= hold["release_at"]
                elif hold["release_kind"] == "sealed":
                    blockers = [row["blocker_program"] for row in tx.execute(
                        "SELECT blocker_program FROM alloc_hold_blockers WHERE hold_id=?",
                        (hold["hold_id"],)).fetchall()]
                    release = bool(blockers) and all(blocker in sealed for blocker in blockers)
                elif hold["release_kind"] == "resume":
                    resumed = resumes.get(hold["program"]) or resumes.get(hold["queue_key"])
                    release = resumed is not None and math.floor(resumed) > math.floor(hold["held_at"])
                if release:
                    tx.execute("UPDATE alloc_holds SET state='released', released_at=?, released_by=?, "
                               "version=version+1, updated_at=?, updated_by=? WHERE hold_id=?",
                               (at, "reconcile", at, "reconcile", hold["hold_id"]))
                    tx.event("alloc.hold_changed", at=at, program=hold["program"], subject=hold["hold_id"],
                             module="alloc", state="released")
                    summary["released_holds"] += 1
            for spike in tx.execute("SELECT * FROM alloc_spikes WHERE state IN ('pending','late')").fetchall():
                new_state = None
                if spike["state"] == "pending" and at >= spike["starts_at"]:
                    new_state = "late"
                if at >= spike["release_by"] and spike["first_spend_at"] is None:
                    new_state = "expired"
                if new_state and new_state != spike["state"]:
                    tx.execute("UPDATE alloc_spikes SET state=?, updated_at=?, updated_by=? WHERE spike_id=?",
                               (new_state, at, "reconcile", spike["spike_id"]))
                    tx.event("alloc.spike_changed", at=at, subject=spike["spike_id"], module="alloc",
                             state=new_state)
                    summary["advanced_spikes"] += 1
            rows = tx.execute(
                "SELECT a.*, m.state AS mail_state FROM alloc_actuations a "
                "LEFT JOIN msg_messages m ON m.id = CAST(a.message_id AS INTEGER) "
                "WHERE a.kind='steer' AND a.submission_state='sent' "
                "AND a.application_state='policy_committed' AND a.message_id IS NOT NULL").fetchall()
            for row in rows:
                message_key = row["message_id"]
                state = (states.get(message_key) or states.get(str(message_key))
                         or (states.get(int(message_key)) if str(message_key).isdigit() else None)
                         or row["mail_state"])
                if state in ("delivered", "acknowledged"):
                    tx.execute("UPDATE alloc_actuations SET application_state='mail_delivered' "
                               "WHERE actuation_id=?", (row["actuation_id"],))
                    tx.event("alloc.actuation_recorded", at=at, program=row["subject"],
                             subject=row["actuation_id"], module="alloc", state="mail_delivered")
                    summary["settled_actuations"] += 1
                elif state in ("returned", "withdrawn", "failed", "expired"):
                    tx.execute("UPDATE alloc_actuations SET application_state='mail_failed' "
                               "WHERE actuation_id=?", (row["actuation_id"],))
                    self._record_notice_tx(tx, {
                        "notice_id": f"steer-mail-failed:{row['actuation_id']}",
                        "look_id": row["look_id"], "scope": "cockpit_attention", "code": "steer_mail_failed",
                        "state": "active", "severity": "action", "subject_program": row["subject"],
                        "signature_sha256": hashlib.sha256(
                            f"steer-mail-failed:{row['actuation_id']}".encode()).hexdigest(),
                        "headline": f"The steer to {row['subject']} could not be delivered; the policy stays enforced",
                    }, now=at)
                    summary["settled_actuations"] += 1
            if sealed:
                marks = ",".join("?" for _ in sealed)
                cleared = tx.execute(
                    f"UPDATE alloc_notices SET state='cleared', cleared_at=? WHERE state IN ('active','pending') "
                    f"AND scope IN ('manager_recommendation','overhead_overrun') "
                    f"AND subject_program IN ({marks})", (at, *sorted(sealed))).rowcount
                summary["cleared_notices"] += cleared
            if any(summary.values()):
                tx.event("alloc.reconciled", at=at, module="alloc", **summary)
        return summary

    # @beacon[
    #   id=engine-alloc@prune_step,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=One bounded retention pass, at most limit rows per table: delete obsolete proposed/superseded/withdrawn directives oldest-first (ON DELETE SET NULL clears a surviving successor's back-pointer), terminal non-newest actuations, old price runs with their cells cascading, clears and marks old artifacts reclaim_eligible without unlinking anything (the eligibility batch selects only rows not already eligible, so a second pass reaches past the first limit), and drops old released holds and finished spikes; returns a frozen cursor the next pass accepts back as after. A no-op until imported_w6_at opens write admission.,
    # ]
    def prune_step(self, now=None, *, after=None, limit: int = 50):
        """Delete at most ``limit`` rows of each expired family; → PruneResult(cursor, deleted, examined, exhausted)."""
        at = _at(now)
        limit = max(0, int(limit))
        if not _admitted(self.store):
            return PruneResult(cursor=after, deleted=0, examined=0, exhausted=True)
        deleted = examined = 0
        with self.store.write("alloc") as tx:
            # directives: proposed/superseded/withdrawn, older than 90 days, unreferenced and unpinned
            rows = tx.execute(
                "SELECT directive_id FROM alloc_directives d WHERE d.disposition IN "
                "('proposed','superseded','withdrawn') AND d.created_at < ? "
                "AND NOT EXISTS (SELECT 1 FROM alloc_actuations a WHERE a.directive_id = d.directive_id) "
                "AND NOT EXISTS (SELECT 1 FROM alloc_queue q WHERE q.pinned_directive_id = d.directive_id) "
                "ORDER BY d.created_at ASC LIMIT ?", (at - PRUNE_DIRECTIVE_SECONDS, limit)).fetchall()
            examined += len(rows)
            for row in rows:
                deleted += tx.execute("DELETE FROM alloc_directives WHERE directive_id=?",
                                      (row["directive_id"],)).rowcount
            # actuations: terminal, older than 90 days, unreferenced as a notice, never the newest per (kind, subject)
            rows = tx.execute(
                "SELECT a.actuation_id FROM alloc_actuations a WHERE a.at < ? "
                "AND a.submission_state != 'submitted' AND a.application_state IN "
                "('mail_delivered','mail_failed','applied','superseded','not_applicable','failed') "
                "AND NOT EXISTS (SELECT 1 FROM alloc_actuations n WHERE n.notice_actuation_id = a.actuation_id) "
                "AND EXISTS (SELECT 1 FROM alloc_actuations b WHERE b.kind = a.kind AND b.subject = a.subject "
                "AND (b.at > a.at OR (b.at = a.at AND b.actuation_id > a.actuation_id))) "
                "ORDER BY a.at ASC LIMIT ?", (at - PRUNE_ACTUATION_SECONDS, limit)).fetchall()
            examined += len(rows)
            for row in rows:
                deleted += tx.execute("DELETE FROM alloc_actuations WHERE actuation_id=?",
                                      (row["actuation_id"],)).rowcount
            # price runs: older than 30 days and not the checkpoint's current look; cells cascade
            look_row = tx.execute("SELECT last_look_id FROM alloc_look_state WHERE scope='*'").fetchone()
            last_look = look_row["last_look_id"] if look_row is not None else None
            if last_look is None:
                where, args = "created_at < ?", (at - PRUNE_PRICE_SECONDS,)
            else:
                where, args = "created_at < ? AND (look_id IS NULL OR look_id != ?)", (
                    at - PRUNE_PRICE_SECONDS, last_look)
            rows = tx.execute(f"SELECT run_id FROM alloc_price_runs WHERE {where} ORDER BY created_at ASC "
                              f"LIMIT ?", (*args, limit)).fetchall()
            examined += len(rows)
            for row in rows:
                deleted += tx.execute("DELETE FROM alloc_price_runs WHERE run_id=?", (row["run_id"],)).rowcount
            # notices: cleared/superseded and older than 30 days
            deleted += tx.execute("DELETE FROM alloc_notices WHERE state IN ('cleared','superseded') "
                                  "AND last_seen_at < ? LIMIT ?",
                                  (at - PRUNE_NOTICE_SECONDS, limit)).rowcount
            # artifacts: mark old ones reclaim-eligible in the database only; files leave in reclaim_artifacts
            if last_look is None:
                artifact_where, artifact_args = "created_at < ?", (at - PRUNE_PRICE_SECONDS,)
            else:
                artifact_where, artifact_args = ("created_at < ? AND (look_id IS NULL OR look_id != ?)",
                                                 (at - PRUNE_PRICE_SECONDS, last_look))
            tx.execute(f"UPDATE alloc_artifacts SET reclaim_eligible=1 WHERE reclaim_eligible=0 AND "
                       f"{artifact_where} AND artifact_id IN (SELECT artifact_id FROM alloc_artifacts WHERE "
                       f"reclaim_eligible=0 AND {artifact_where} ORDER BY created_at ASC LIMIT ?)",
                       (*artifact_args, *artifact_args, limit))
            # holds and spikes: finished long ago
            deleted += tx.execute("DELETE FROM alloc_holds WHERE state IN ('released','lifted') "
                                  "AND released_at IS NOT NULL AND released_at < ? LIMIT ?",
                                  (at - PRUNE_ACTUATION_SECONDS, limit)).rowcount
            deleted += tx.execute("DELETE FROM alloc_spikes WHERE state IN ('started','expired') "
                                  "AND release_by < ? LIMIT ?",
                                  (at - PRUNE_ACTUATION_SECONDS, limit)).rowcount
            if deleted:
                tx.event("alloc.reconciled", at=at, module="alloc", deleted=deleted, stage="retention")
        cursor = {"pass": (after or {}).get("pass", 0) + 1 if isinstance(after, Mapping) else 1,
                  "deleted": deleted}
        return PruneResult(cursor=cursor, deleted=deleted, examined=examined, exhausted=deleted == 0)

    # @beacon[
    #   id=engine-alloc@reclaim_artifacts,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Unlink reclaim_eligible=1 registered artifact files strictly beneath $XDG_STATE_HOME/opencode-companion/allocator (ignores $OC_ALLOCATOR_STATE) and delete their rows, bounded by limit (32) and budget_s (10.0), swallowing per-file OSError; never runs inside Keeper.run_pass.,
    # ]
    def reclaim_artifacts(self, limit: int = 32, budget_s: float = 10.0):
        """Delete reclaim-eligible artifact files and rows; → the number of artifacts removed."""
        limit = max(0, int(limit))
        deadline = time.monotonic() + max(0.0, float(budget_s))
        root = _artifact_root().resolve()
        removed = 0
        with self.store.write("alloc") as tx:
            rows = tx.execute("SELECT artifact_id, path FROM alloc_artifacts WHERE reclaim_eligible=1 "
                              "ORDER BY created_at ASC LIMIT ?", (limit,)).fetchall()
            for row in rows:
                if time.monotonic() > deadline:
                    break
                path = Path(row["path"]).expanduser().resolve()
                if root not in path.parents:
                    continue
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
                removed += tx.execute("DELETE FROM alloc_artifacts WHERE artifact_id=?",
                                      (row["artifact_id"],)).rowcount
        return removed

    # ------------------------------------------------------------------ three-phase external actuation

    # @beacon[
    #   id=engine-alloc@begin_external_actuation,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Write-ahead one external start/login_switch BEFORE the spawn, in one alloc transaction: the C15 witnesses, no live start or in-flight switch, start_attempted set, and the calling look's own proc_witness recorded with child_pid NULL so a crash leaves recoverable ownership evidence. Only a mode='live' row consumes start_attempted or is seen as an in-flight start/switch, so a dry run or rehearsal never refuses a real one. A queued start that has no program root yet resolves its row by that unrooted queue:<digest> key, so its witnesses and start_attempted apply to the row that actually exists.,
    # ]
    def begin_external_actuation(self, *, kind, subject, look_id, slot, actuation_id=None, program=None,
                                 mode: str = "live", pool: str = "", selected_account: str = "",
                                 target_account: str = "", decision_kind: str = "",
                                 decision_sequence: int = 0, edge_anchor=None,
                                 expected_queue_version=UNSET, expected_hold_id=UNSET,
                                 expected_ladders_revision=UNSET, expected_budget_revision=UNSET,
                                 owner_pid=None, owner_start_ticks=None, owner_boot_id=None, now=None):
        """Write-ahead one external start/switch before the spawn; → the actuation row."""
        _require_admitted(self.store)
        at = _at(now)
        ident = actuation_id or f"{kind}:{look_id}:{slot}"
        prog_key = (canonical_program(program)
                    if program is not None and str(program).strip().startswith("[ap:") else None)
        with self.store.write("alloc") as tx:
            # A queued start that has no program root yet keys its row ``queue:<digest>`` and its queue row by
            # that same key, so the witness, the hold and start_attempted all resolve on the unrooted row.
            if prog_key is not None:
                queue_row = tx.execute("SELECT queue_key, start_attempted, version FROM alloc_queue "
                                       "WHERE program=? OR queue_key=?", (prog_key, subject)).fetchone()
            else:
                queue_row = tx.execute("SELECT queue_key, start_attempted, version FROM alloc_queue "
                                       "WHERE queue_key=? OR program=?", (subject, subject)).fetchone()
            queue_key = queue_row["queue_key"] if queue_row is not None else (prog_key or subject or "")
            if expected_queue_version is not UNSET:
                current = queue_row["version"] if queue_row is not None else 0
                if expected_queue_version != current:
                    raise ConflictError("stale_queue_version")
            active_hold = tx.execute("SELECT hold_id, version FROM alloc_holds WHERE queue_key=? "
                                     "AND state='active'", (queue_key,)).fetchone()
            if expected_hold_id is not UNSET:
                if expected_hold_id is None:
                    if active_hold is not None:
                        raise ConflictError("stale_hold_absent_now_active")
                elif active_hold is None or active_hold["hold_id"] != expected_hold_id:
                    raise ConflictError("stale_hold_version")
            look_row = tx.execute("SELECT ladders_revision, budget_revision FROM alloc_look_state "
                                  "WHERE scope='*'").fetchone()
            if expected_ladders_revision is not UNSET and (
                    look_row is None or look_row["ladders_revision"] != expected_ladders_revision):
                raise ConflictError("stale_ladders_or_budget_revision")
            if expected_budget_revision is not UNSET and (
                    look_row is None or look_row["budget_revision"] != expected_budget_revision):
                raise ConflictError("stale_ladders_or_budget_revision")
            if kind == "start":
                if queue_row is None:
                    raise ConflictError("stale_queue_version")
                # Only a real start holds the queue's one attempt: a dry run or rehearsal never consumes it.
                if mode == "live" and queue_row["start_attempted"]:
                    raise ConflictError("start_already_attempted")
                live = tx.execute("SELECT 1 FROM alloc_actuations WHERE kind='start' AND mode='live' AND subject=? "
                                  "AND submission_state IN ('submitted','sent','uncertain')",
                                  (subject,)).fetchone()
                if live is not None:
                    raise ConflictError("start_already_attempted")
                if mode == "live":
                    tx.execute("UPDATE alloc_queue SET start_attempted=1, updated_at=?, updated_by=? "
                               "WHERE queue_key=?", (at, "allocator_loop", queue_key))
            elif kind == "login_switch":
                live = tx.execute("SELECT 1 FROM alloc_actuations WHERE kind='login_switch' AND mode='live' AND pool=? "
                                  "AND selected_account=? AND target_account=? "
                                  "AND submission_state IN ('submitted','sent','uncertain') "
                                  "AND application_state NOT IN "
                                  "('applied','failed','superseded','not_applicable')",
                                  (pool, selected_account, target_account)).fetchone()
                if live is not None:
                    raise ConflictError("login_switch_in_flight")
            witness = _owner_witness()
            if owner_pid is not None:
                witness = {"owner_pid": int(owner_pid), "owner_start_ticks": owner_start_ticks,
                           "owner_boot_id": owner_boot_id or ""}
            row = {"actuation_id": ident, "look_id": look_id, "slot": int(slot), "kind": kind, "subject": subject,
                   "mode": mode, "submission_state": "submitted", "application_state": "pending",
                   "pool": pool, "selected_account": selected_account, "target_account": target_account,
                   "decision_kind": decision_kind, "decision_sequence": int(decision_sequence),
                   "edge_anchor": edge_anchor, "at": at, **witness}
            _insert_row(tx, "alloc_actuations", row)
            tx.event("alloc.actuation_recorded", at=at, program=prog_key, subject=ident, module="alloc",
                     submission_state="submitted")
            return _row_dict(tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                        (ident,)).fetchone())

    # @beacon[
    #   id=engine-alloc@attach_external_child,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Witness the spawned child's pid, its own process-group id, start ticks and boot id immediately after Popen(start_new_session=True) and before waiting, so a later resolve can prove the group dead rather than guess.,
    # ]
    def attach_external_child(self, actuation_id, *, child_pid, child_pgid, child_start_ticks=None,
                              child_boot_id="", now=None):
        """Witness the spawned child's identity before waiting on it; → the updated actuation row."""
        _require_admitted(self.store)
        at = _at(now)
        with self.store.write("alloc") as tx:
            if not tx.execute("SELECT 1 FROM alloc_actuations WHERE actuation_id=?",
                              (actuation_id,)).fetchone():
                raise ConflictError("unknown_actuation")
            tx.execute("UPDATE alloc_actuations SET child_pid=?, child_pgid=?, child_start_ticks=?, "
                       "child_boot_id=? WHERE actuation_id=?",
                       (int(child_pid), int(child_pgid), child_start_ticks, child_boot_id, actuation_id))
            return _row_dict(tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                        (actuation_id,)).fetchone())

    # @beacon[
    #   id=engine-alloc@finish_external_actuation,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Record a spawned external start or login_switch child's final submission_state and application_state in alloc_actuations, updating alloc_queue.started_root or alloc_look_state.login_stands_json and emitting alloc.actuation_recorded.,
    # ]
    def finish_external_actuation(self, actuation_id, *, submission_state, application_state,
                                  started_root=None, login_stands=None, notice_actuation_id=None,
                                  error_code: str = "", detail=None, now=None):
        """Record the child's outcome after it exits; → the updated actuation row."""
        _require_admitted(self.store)
        at = _at(now)
        with self.store.write("alloc") as tx:
            clauses = ["submission_state=?", "application_state=?"]
            args = [submission_state, application_state]
            if started_root is not None:
                clauses += ["started_root=?", "at=?"]
                args += [started_root, at]
            if notice_actuation_id is not None:
                clauses.append("notice_actuation_id=?")
                args.append(notice_actuation_id)
            if error_code:
                clauses.append("error_code=?")
                args.append(error_code)
            if detail is not None:
                clauses.append("detail_json=?")
                args.append(_dump(detail))
            args.append(actuation_id)
            cursor = tx.execute(f"UPDATE alloc_actuations SET {','.join(clauses)} WHERE actuation_id=?",
                                tuple(args))
            if cursor.rowcount != 1:
                raise ConflictError("unknown_actuation")
            row = tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?", (actuation_id,)).fetchone()
            if started_root is not None and row["subject"]:
                tx.execute("UPDATE alloc_queue SET started_root=?, updated_at=?, updated_by=? "
                           "WHERE queue_key=? OR program=?",
                           (started_root, at, "allocator_loop", row["subject"], row["subject"]))
            if login_stands is not None:
                # The login selection is global standing state, not an actuation column.
                current = tx.execute("SELECT login_stands_json FROM alloc_look_state WHERE scope='*'").fetchone()
                merged = json.loads(current["login_stands_json"]) if current is not None else {}
                merged.update(login_stands)
                tx.execute("UPDATE alloc_look_state SET login_stands_json=? WHERE scope='*'", (_dump(merged),))
            tx.event("alloc.actuation_recorded", at=at, subject=actuation_id, module="alloc",
                     submission_state=submission_state, application_state=application_state)
            return _row_dict(row)

    # @beacon[
    #   id=engine-alloc@resolve_external_actuation,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Resolve a crashed start/login_switch honestly: write admission first, then refuse an already-settled row, a kind its outcome cannot describe, or a fail-closed witness (an unreadable or mismatched non-null PID and an unreadable /proc both raise, while a NULL child_pid still routes to the explicit operator override); refuse while the owner look or the spawned child's process group is alive even under --override-uncertainty, verify a witnessed child group dead before unlocking, and on a confirmation require the program root to exist in meta_programs when that table exists; effect_confirmed, child_dead_verified and operator_uncertainty_override are recorded distinctly and the covering start_unconfirmed / login_switch_due notices are cleared in the same transaction, with an unrooted queue:<digest> start row matched by its own key.,
    # ]
    def resolve_external_actuation(self, actuation_id, *, outcome, reason, root=None,
                                   override_uncertainty: bool = False, now=None):
        """Settle an uncertain external actuation; → the updated row; refuses while any effect can still land."""
        _require_admitted(self.store)
        at = _at(now)
        if outcome not in ("confirmed", "never-started", "not-switched"):
            raise ValueError(f"unknown resolution outcome: {outcome!r}")
        with self.store.write("alloc") as tx:
            row = tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?", (actuation_id,)).fetchone()
            if row is None:
                raise ConflictError("unknown_actuation")
            if row["submission_state"] not in ("submitted", "uncertain"):
                raise ConflictError(f"actuation_already_settled: {row['submission_state']}")
            if row["kind"] not in ("start", "login_switch"):
                raise ValueError(f"unsupported actuation kind for resolve: {row['kind']!r}")
            if outcome == "never-started" and row["kind"] != "start":
                raise ValueError("outcome 'never-started' applies only to 'start' actuations")
            if outcome == "not-switched" and row["kind"] != "login_switch":
                raise ValueError("outcome 'not-switched' applies only to 'login_switch' actuations")
            owner = {"pid": row["owner_pid"], "start_ticks": row["owner_start_ticks"],
                     "boot_id": row["owner_boot_id"] or None}
            child = {"pid": row["child_pid"], "start_ticks": row["child_start_ticks"],
                     "boot_id": row["child_boot_id"] or None}
            if _witness_alive(owner, label="owner"):
                raise CoverageError("owner_look_still_alive")
            # Every outcome, a confirmation included, is refused while the spawned child or any member of its
            # process group is still alive: a live effect is never settled by hand.
            if (_witness_alive(child, label="child")
                    or _process_group_alive(row["child_pgid"], row["child_boot_id"] or None)):
                raise CoverageError("external_child_still_alive")
            if outcome == "confirmed":
                started = None
                if row["kind"] == "start":
                    started = canonical_program(root) if root else row["started_root"]
                    if not started:
                        raise ConflictError("missing_root")
                    if tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                                  "name='meta_programs'").fetchone():
                        # A real engine database knows its programs; a confirmed root it has never indexed is a
                        # guess, not an effect. A bare store without that table keeps the confirmation.
                        known = tx.execute("SELECT 1 FROM meta_programs WHERE handle=? OR core=? OR core=?",
                                           (started, started, started[4:-1])).fetchone()
                        if known is None:
                            raise CoverageError(f"unverified_confirmed_root: {started} not found in meta_programs")
                    tx.execute("UPDATE alloc_actuations SET submission_state='sent', "
                               "application_state='applied', started_root=?, resolution_basis='effect_confirmed', "
                               "at=? WHERE actuation_id=?", (started, at, actuation_id))
                    tx.execute("UPDATE alloc_queue SET started_root=?, updated_at=?, updated_by=? "
                               "WHERE queue_key=? OR program=?",
                               (started, at, "manager", row["subject"], row["subject"]))
                else:
                    tx.execute("UPDATE alloc_actuations SET submission_state='sent', "
                               "application_state='applied', resolution_basis='effect_confirmed', at=? "
                               "WHERE actuation_id=?", (at, actuation_id))
                    if row["pool"] and row["target_account"]:
                        current = tx.execute("SELECT login_stands_json FROM alloc_look_state "
                                             "WHERE scope='*'").fetchone()
                        stands = json.loads(current["login_stands_json"]) if current is not None else {}
                        stands[row["pool"]] = {"selected": row["target_account"], "since": at}
                        tx.execute("UPDATE alloc_look_state SET login_stands_json=? WHERE scope='*'",
                                   (_dump(stands),))
                self._clear_actuation_notices(tx, row, at=at, started=started)
                tx.event("alloc.actuation_resolved", at=at, subject=actuation_id, module="alloc",
                         outcome="confirmed", basis="effect_confirmed", reason=reason)
                return _row_dict(tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                            (actuation_id,)).fetchone())
            if row["child_pid"] is None:
                if not override_uncertainty:
                    raise CoverageError("unwitnessed_spawn_window_requires_override")
                basis = "operator_uncertainty_override"
            else:
                basis = "child_dead_verified"
            tx.execute("UPDATE alloc_actuations SET submission_state='failed', application_state='failed', "
                       "resolution_basis=?, error_code=?, at=? WHERE actuation_id=?",
                       (basis, f"external_{outcome}", at, actuation_id))
            if row["kind"] == "start":
                tx.execute("UPDATE alloc_queue SET start_attempted=0, updated_at=?, updated_by=? "
                           "WHERE queue_key=? OR program=?",
                           (at, "manager", row["subject"], row["subject"]))
            self._clear_actuation_notices(tx, row, at=at)
            tx.event("alloc.actuation_resolved", at=at, subject=actuation_id, module="alloc",
                     outcome=outcome, basis=basis, reason=reason)
            return _row_dict(tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                        (actuation_id,)).fetchone())

    def _clear_actuation_notices(self, tx, row, *, at, started=None):
        """Clear the notices an actuation of ``row`` kept open, inside the resolving transaction.

        A start's ``start_unconfirmed`` notice and a switch's ``login_switch_due`` notice are the attention rows the
        resolution answers, so they leave with it; matching is by program/pool, by the notice's look and by the
        actuation id its notice_id carries, with no JSON selection over the notice detail.
        """
        cleared = 0
        if row["kind"] == "start":
            handles = []
            for value in (row["subject"], started):
                if value and str(value).strip().startswith(("[ap:", "program:")):
                    handle = canonical_program(value)
                    if handle not in handles:
                        handles.append(handle)
            like = f"%{row['actuation_id']}%"
            if handles:
                marks = ",".join("?" for _ in handles)
                cleared += tx.execute(
                    "UPDATE alloc_notices SET state='cleared', cleared_at=? WHERE state IN ('active','pending') "
                    f"AND code='start_unconfirmed' AND (subject_program IN ({marks}) OR look_id=? "
                    "OR notice_id LIKE ?)", (at, *handles, row["look_id"], like)).rowcount
            else:
                cleared += tx.execute(
                    "UPDATE alloc_notices SET state='cleared', cleared_at=? WHERE state IN ('active','pending') "
                    "AND code='start_unconfirmed' AND (look_id=? OR notice_id LIKE ? "
                    "OR (subject_program IS NULL AND instr(headline, ?) > 0))",
                    (at, row["look_id"], like, str(row["subject"] or ""))).rowcount
        elif row["kind"] == "login_switch":
            like = f"%{row['actuation_id']}%"
            if row["pool"]:
                cleared += tx.execute(
                    "UPDATE alloc_notices SET state='cleared', cleared_at=? WHERE state IN ('active','pending') "
                    "AND code='login_switch_due' AND (subject_pool=? OR look_id=? OR notice_id LIKE ?)",
                    (at, row["pool"], row["look_id"], like)).rowcount
            else:
                cleared += tx.execute(
                    "UPDATE alloc_notices SET state='cleared', cleared_at=? WHERE state IN ('active','pending') "
                    "AND code='login_switch_due' AND (look_id=? OR notice_id LIKE ?)",
                    (at, row["look_id"], like)).rowcount
        return cleared

    # @beacon[
    #   id=engine-alloc@record_actuation,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Record one already-observed allocator action as an actuation row in ONE alloc transaction, idempotent on its own actuation_id: Manager, login and overhead notices, a reconciliation steer or a non-live attempt, with the credit snapshots, the decision sequence and edge anchor and, for a covering notice, the covered row's notice_actuation_id stamped in the same commit.,
    # ]
    def record_actuation(self, *, actuation_id, look_id, slot, kind, subject, mode: str = "live",
                         submission_state: str = "sent", application_state: str = "applied",
                         pool: str = "", selected_account: str = "", target_account: str = "",
                         decision_kind: str = "", decision_sequence: int = 0, edge_anchor=None,
                         notice_actuation_id=None, covered_actuation_id=None, batch_sequence: int = 0,
                         line_changed: int = 0, seat_changed: int = 0, credit_at_change=None,
                         line_credit_at_change=None, detail=None, now=None):
        """Record one observed action; an identical retry returns the committed row unchanged."""
        _require_admitted(self.store)
        at = _at(now)
        with self.store.write("alloc") as tx:
            existing = tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                  (actuation_id,)).fetchone()
            if existing is not None:
                return _row_dict(existing)
            row = {"actuation_id": actuation_id, "look_id": look_id, "slot": int(slot), "kind": kind,
                   "subject": subject, "mode": mode, "submission_state": submission_state,
                   "application_state": application_state, "pool": pool,
                   "selected_account": selected_account, "target_account": target_account,
                   "decision_kind": decision_kind, "decision_sequence": int(decision_sequence),
                   "edge_anchor": edge_anchor, "batch_sequence": int(batch_sequence),
                   "line_changed": int(bool(line_changed)), "seat_changed": int(bool(seat_changed)),
                   "credit_at_change_json": credit_at_change or {},
                   "line_credit_at_change_json": line_credit_at_change or {},
                   "detail_json": detail or {}, "at": at}
            if notice_actuation_id is not None:
                row["notice_actuation_id"] = notice_actuation_id
            _insert_row(tx, "alloc_actuations", row)
            if covered_actuation_id is not None:
                tx.execute("UPDATE alloc_actuations SET notice_actuation_id=? WHERE actuation_id=?",
                           (actuation_id, covered_actuation_id))
            tx.event("alloc.actuation_recorded", at=at, subject=actuation_id, module="alloc",
                     actuation_kind=kind, submission_state=submission_state,
                     application_state=application_state)
            return _row_dict(tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                        (actuation_id,)).fetchone())

    # @beacon[
    #   id=engine-alloc@mark_actuation_uncertain,
    #   slice_labels=opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Turn a crashed look's own submitted external actuation into 'uncertain' with its error code in one alloc transaction, leaving every owner_* and child_* proc_witness column untouched so a later resolve still proves the process group dead.,
    # ]
    def mark_actuation_uncertain(self, actuation_id, *, error_code: str = "interrupted", now=None):
        """Mark a crashed submit uncertain; → the updated row; only a still-submitted row may move."""
        _require_admitted(self.store)
        at = _at(now)
        with self.store.write("alloc") as tx:
            cursor = tx.execute("UPDATE alloc_actuations SET submission_state='uncertain', error_code=? "
                                "WHERE actuation_id=? AND submission_state='submitted'",
                                (error_code, actuation_id))
            if cursor.rowcount != 1:
                raise ConflictError("unknown_or_settled_actuation")
            tx.event("alloc.actuation_recorded", at=at, subject=actuation_id, module="alloc",
                     submission_state="uncertain", application_state="pending")
            return _row_dict(tx.execute("SELECT * FROM alloc_actuations WHERE actuation_id=?",
                                        (actuation_id,)).fetchone())

    def _require_live_conductor(self, tx, program, session):
        """Re-verify the calling Conductor inside the open transaction; a sealed/handed-over program refuses.

        Every authority table is looked up through ``sqlite_master`` first, so a store where a later unit dropped
        ``meta_tenures`` (or an earlier one never had ``seats_tenures``) answers on what it does have instead of
        raising ``OperationalError``: the legacy ``meta_tenures`` tenure when it exists, else the ``seats_tenures``
        contract in either its pre-``W4-A`` (role-keyed) or widened (``scope``/``state``) shape.
        """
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
        if "scope" in cols:   # W4-A's widened contract: a program-scoped conductor tenure, open and not ended
            scope_val = f"program:{prog}"
            sql = ("SELECT session FROM seats_tenures WHERE scope=? AND role='conductor' AND session=? "
                   "AND ended_at IS NULL")
            if "state" in cols:
                sql += " AND state='open'"
            seat = tx.execute(sql, (scope_val, session)).fetchone()
        else:   # the pre-W4-A shape keys the tenure by the program itself
            seat = tx.execute("SELECT session FROM seats_tenures WHERE role=? AND session=? AND ended_at IS NULL",
                              (prog, session)).fetchone()
        if seat is None:
            raise ConductorRetiredError(f"{prog}: {session} holds no live tenure")

    def _check_conductor_programs(self, tx, programs, caller_conductor_session):
        """Re-verify the caller's tenure for every program a write targets, inside its own open transaction.

        A caller that names no Conductor session (Dan, the Manager, an internal writer) is never fenced; a named one
        is checked against each distinct program handle the write touches before anything is written.
        """
        if not caller_conductor_session:
            return
        seen = []
        for value in programs or ():
            if value is None:
                continue
            text = str(value).strip()
            if not text.startswith(("[ap:", "program:")):
                continue   # an unrooted queue:<digest> key names no program authority
            prog = canonical_program(text)
            if prog not in seen:
                seen.append(prog)
        for prog in seen:
            self._require_live_conductor(tx, prog, caller_conductor_session)

    # ------------------------------------------------------------------ per-table CRUD/CAS helpers

    def set_look_budget(self, *, openrouter_dollars_a_day=UNSET, claude_reserve_points_a_day=UNSET,
                        expected_budget_revision=UNSET, now=None):
        """Change the global standing budgets and bump ``budget_revision`` once."""
        at = _at(now)
        _require_admitted(self.store)
        with self.store.write("alloc") as tx:
            row = tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone()
            if row is None:
                raise CoverageError("w6_cutover_import_required")
            if expected_budget_revision is not UNSET and row["budget_revision"] != expected_budget_revision:
                raise ConflictError("stale_ladders_or_budget_revision")
            clauses, args = [], []
            for column, value in (("openrouter_dollars_a_day", openrouter_dollars_a_day),
                                  ("claude_reserve_points_a_day", claude_reserve_points_a_day)):
                if value is not UNSET:
                    clauses.append(f"{column}=?")
                    args.append(None if value is None else _number(value, column))
            clauses.append("budget_revision=budget_revision+1")
            args.append(row["scope"])
            tx.execute(f"UPDATE alloc_look_state SET {','.join(clauses)} WHERE scope=?", tuple(args))
            tx.event("alloc.reconciled", at=at, module="alloc", stage="budget")
            return _row_dict(tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone())

    def set_loop_state(self, *, loop_mode=UNSET, loop_frozen=UNSET, acting_on=UNSET, last_look_id=UNSET,
                       chatgpt_edge_anchor=UNSET, chatgpt_edge_reset_at=UNSET, login_stands=UNSET, now=None):
        """Write the global deterministic-loop control fields without touching the spend cursor."""
        at = _at(now)
        _require_admitted(self.store)
        with self.store.write("alloc") as tx:
            clauses, args = [], []
            for column, value, encode in (
                    ("loop_mode", loop_mode, None), ("loop_frozen", loop_frozen, None),
                    ("acting_on_json", acting_on, _dump), ("last_look_id", last_look_id, None),
                    ("chatgpt_edge_anchor", chatgpt_edge_anchor, None),
                    ("chatgpt_edge_reset_at", chatgpt_edge_reset_at, None),
                    ("login_stands_json", login_stands, _dump)):
                if value is UNSET:
                    continue
                clauses.append(f"{column}=?")
                args.append(encode(value) if encode else value)
            if not clauses:
                return _row_dict(tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone())
            args.append("*")
            tx.execute(f"UPDATE alloc_look_state SET {','.join(clauses)} WHERE scope=?", tuple(args))
            return _row_dict(tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone())

    def create_queue_entry(self, *, row=None, now=None, updated_by: str = "allocator",
                           caller_conductor_session=None, **fields):
        """Insert one queue row; → the stored row mapping."""
        _require_admitted(self.store)
        at = _at(fields.get("now", now))
        data = _table_content("alloc_queue", row, fields)
        _validate_queue_fields(data, require_declared=True)
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        data.setdefault("version", 1)
        data.setdefault("source", "allocator")
        with self.store.write("alloc") as tx:
            self._check_conductor_programs(tx, [data.get("program"), data.get("queue_key")],
                                           caller_conductor_session)
            _insert_row(tx, "alloc_queue", data)
        return data

    def set_queue_entry(self, *, queue_key, row=None, expected_version=UNSET, now=None,
                        updated_by: str = "allocator", caller_conductor_session=None, **fields):
        """Version-CAS update of one queue row; → the row mapping written."""
        _require_admitted(self.store)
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
        _require_admitted(self.store)
        at = _at(now)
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
        """Insert one hold row; → the stored row mapping."""
        _require_admitted(self.store)
        at = _at(fields.get("now", now))
        data = _table_content("alloc_holds", row, fields)
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        data.setdefault("version", 1)
        with self.store.write("alloc") as tx:
            if caller_conductor_session:
                program, qrow = data.get("program"), None
                if program is None and data.get("queue_key"):
                    # A hold on an unrooted queue:<digest> row takes its program from that queue row.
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
        _require_admitted(self.store)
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
        _require_admitted(self.store)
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
        """Insert one spike with its explicit programs/families; an empty family set means every family."""
        _require_admitted(self.store)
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
        _require_admitted(self.store)
        at = _at(fields.get("now", now))
        data = _content(row, fields)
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

    def mark_spike_started(self, *, spike_id, first_spend_at=UNSET, expected_version=UNSET,
                           now=None, updated_by: str = "oc_posture"):
        """Record the first spend that moves a spike ``pending|late`` → ``started``."""
        at = _at(now)
        _require_admitted(self.store)
        with self.store.write("alloc") as tx:
            row = tx.execute("SELECT * FROM alloc_spikes WHERE spike_id=?", (spike_id,)).fetchone()
            if row is None:
                raise ConflictError("unknown_spike")
            if expected_version is not UNSET and row["version"] != expected_version:
                raise ConflictError("stale_spike_version")
            if row["state"] not in ("pending", "late"):
                return _row_dict(row)
            spent = at if first_spend_at is UNSET else _number(first_spend_at, "first_spend_at")
            tx.execute("UPDATE alloc_spikes SET state='started', first_spend_at=?, version=version+1, "
                       "updated_at=?, updated_by=? WHERE spike_id=?", (spent, at, updated_by, spike_id))
            tx.event("alloc.spike_changed", at=at, subject=spike_id, module="alloc", state="started")
            return _row_dict(tx.execute("SELECT * FROM alloc_spikes WHERE spike_id=?", (spike_id,)).fetchone())

    def create_ladder(self, *, row=None, rungs=(), now=None, updated_by: str = "allocator",
                      caller_conductor_session=None, **fields):
        """Insert one ladder and its ordered rungs, bumping ``ladders_revision`` once."""
        _require_admitted(self.store)
        at = _at(fields.get("now", now))
        data = _table_content("alloc_ladders", row, fields)
        data.setdefault("updated_at", at)
        data.setdefault("updated_by", updated_by)
        data.setdefault("version", 1)
        data.setdefault("source", "allocator")
        with self.store.write("alloc") as tx:
            if data.get("scope_kind") == "program" and caller_conductor_session:
                self._check_conductor_programs(tx, [data.get("scope_key")], caller_conductor_session)
            _insert_row(tx, "alloc_ladders", data)
            for rung in rungs or ():
                _insert_row(tx, "alloc_ladder_rungs", rung.to_row() if isinstance(rung, LadderRung) else dict(rung))
            tx.execute("UPDATE alloc_look_state SET ladders_revision=ladders_revision+1 WHERE scope='*'")
        return data

    def set_ladder(self, *, ladder_id, row=None, expected_version=UNSET, now=None,
                   updated_by: str = "allocator", caller_conductor_session=None, **fields):
        """Version-CAS update of one ladder header, bumping ``ladders_revision``."""
        _require_admitted(self.store)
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
            tx.execute("UPDATE alloc_look_state SET ladders_revision=ladders_revision+1 WHERE scope='*'")
        return data

    def set_ladder_rungs(self, *, ladder_id, rungs, expected_version=UNSET, now=None,
                         updated_by: str = "allocator", caller_conductor_session=None):
        """Replace one ladder's rungs and bump ``ladders_revision`` once."""
        _require_admitted(self.store)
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
            tx.execute("UPDATE alloc_look_state SET ladders_revision=ladders_revision+1 WHERE scope='*'")
        return {"ladder_id": ladder_id, "rungs": len(list(rungs or ()))}

    def remove_ladder(self, *, ladder_id, expected_version=UNSET, now=None, caller_conductor_session=None):
        """Delete one ladder and its rungs, bumping ``ladders_revision``."""
        _require_admitted(self.store)
        at = _at(now)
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
            tx.execute("UPDATE alloc_look_state SET ladders_revision=ladders_revision+1 WHERE scope='*'")
        return 1

    def record_price_run(self, *, run_id, look_id=None, program=None, seed: int = 1, basis_fingerprint: str = "",
                         schema_version: str = "allocator-price-run/1", created_at=None, duration_ms: int = 0,
                         cells=(), now=None):
        """Persist one deterministic pricing run and its typed cells; → the run mapping."""
        _require_admitted(self.store)
        at = _at(created_at if created_at is not None else now)
        run = {"run_id": run_id, "look_id": look_id, "program": canonical_program(program) if program else None,
               "seed": int(seed), "basis_fingerprint": basis_fingerprint, "schema_version": schema_version,
               "created_at": at, "duration_ms": int(duration_ms)}
        with self.store.write("alloc") as tx:
            _insert_row(tx, "alloc_price_runs", run)
            for cell in cells or ():
                data = cell.to_row() if isinstance(cell, PriceCell) else dict(cell)
                data.setdefault("run_id", run_id)
                if not data.get("cell_id"):
                    # A supplied cell may omit its opaque id; derive the same deterministic SHA-256 prefix over its
                    # natural key that §6.1 names, so every stored cell is identifiable and lossless.
                    natural = [run_id, data.get("program"), data.get("ladder"), data.get("role"),
                               data.get("agent"), data.get("account"), data.get("window_id")]
                    data["cell_id"] = hashlib.sha256(_dump(natural).encode("utf-8")).hexdigest()[:32]
                _insert_row(tx, "alloc_price_cells", data)
            tx.event("alloc.price_run_recorded", at=at, subject=run_id, module="alloc")
        return run

    def register_artifact(self, *, artifact_id, look_id, artifact_kind, path, sha256, size_bytes,
                          schema_name: str = "", reclaim_eligible: int = 0, created_at=None, now=None):
        """Register one look/problem/cockpit artifact; → the row mapping."""
        _require_admitted(self.store)
        at = _at(created_at if created_at is not None else now)
        data = {"artifact_id": artifact_id, "look_id": look_id, "artifact_kind": artifact_kind, "path": str(path),
                "sha256": sha256, "size_bytes": int(size_bytes), "schema_name": schema_name,
                "reclaim_eligible": int(bool(reclaim_eligible)), "created_at": at}
        with self.store.write("alloc") as tx:
            _insert_row(tx, "alloc_artifacts", data)
            tx.event("alloc.artifact_registered", at=at, subject=artifact_id, module="alloc")
        return data

    def record_notice(self, *, row=None, now=None, **fields):
        """Upsert one typed notice by its deterministic key; → the row mapping."""
        _require_admitted(self.store)
        at = _at(fields.get("now", now))
        with self.store.write("alloc") as tx:
            return self._record_notice_tx(tx, {**(row or {}), **fields}, now=at)

    def _record_notice_tx(self, tx, notice, *, now):
        data = notice.to_row() if isinstance(notice, NoticeRecord) else dict(notice)
        data.setdefault("state", "active")
        data.setdefault("severity", "info")
        data.setdefault("first_seen_at", now)
        data.setdefault("last_seen_at", now)
        data.setdefault("signature_sha256", hashlib.sha256(
            f"{data.get('look_id')}:{data.get('scope')}:{data.get('code')}:{data.get('notice_id')}".encode()
        ).hexdigest())
        if "notice_id" not in data or "look_id" not in data or "scope" not in data or "code" not in data:
            raise ValueError("a notice needs notice_id, look_id, scope and code")
        existing = tx.execute("SELECT 1 FROM alloc_notices WHERE notice_id=?", (data["notice_id"],)).fetchone()
        if existing is None:
            _insert_row(tx, "alloc_notices", data)
            tx.event("alloc.notice_recorded", at=now, subject=data["notice_id"], module="alloc")
        else:
            tx.execute("UPDATE alloc_notices SET last_seen_at=?, observed_count=observed_count+1, "
                       "state=?, severity=?, headline=? WHERE notice_id=?",
                       (now, data["state"], data["severity"], data.get("headline", ""), data["notice_id"]))
        return data


def _legacy_block(note, key):
    """Strict cutover-only parser; malformed active YAML is an error, not an empty policy."""
    import yaml
    blocks = re.findall(r"```ya?ml[^\n]*\n(.*?)```", str(note or ""), re.S | re.I)
    found = []
    for text in blocks:
        if not re.search(rf"(?m)^{re.escape(key)}\s*:", text):
            continue
        body = yaml.safe_load(text)
        value = body.get(key) if isinstance(body, dict) else None
        if not isinstance(value, dict):
            raise ValueError(f"{key} is not a mapping")
        found.append(value)
    return found[-1] if found else None


def _legacy_policy(entry):
    from oc_seat_posture import family_words
    _legacy_block(entry.get("note"), "program_interface")  # Validate active root structure even when no pointer is used.
    policy = _legacy_block(entry.get("note"), "policy") or {}
    quick = entry.get("quick_state") or _legacy_block(entry.get("note"), "quick_state")
    conductor = entry.get("conductor_state") or _legacy_block(
        entry.get("state_note") or entry.get("conductor_note"), "conductor_state")
    block = (conductor or {}).get("allocator") or (quick or {}).get("allocator") or entry.get("allocator") or {}
    if not isinstance(block, dict):
        raise ValueError("legacy allocator is not a mapping")
    summary = block.get("last_line") or block.get("line_summary")
    closed = block.get("closed")
    if closed is None:
        hit = re.search(r"(?:^|·)\s*closed:\s*([^·]*)", str(summary or "").split(" · why: ", 1)[0])
        closed = hit[1] if hit else []
    seats = block.get("seats")
    if seats is None:
        seats = {}
    extra = block.get("extra_seats")
    if extra is None:
        extra = []
    if not isinstance(seats, dict):
        raise ValueError("legacy seats is not a mapping")
    if not isinstance(extra, (list, tuple)):
        raise ValueError("legacy extra_seats is not a list")
    if not seats and summary:
        hit = re.search(r"(?:^|·)\s*seats:\s*([^·]*)", str(summary).split(" · why: ", 1)[0])
        for piece in hit[1].split(";") if hit else ():
            match = re.fullmatch(r"\s*(.+?)\s+([A-Za-z0-9]+(?:-[A-Za-z0-9]+)+)\s*", piece)
            if match:
                seats.update((r.strip(), match[2]) for r in match[1].split(","))
            else:
                extra = [*extra, *re.findall(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b", piece)]
    state = block.get("state", "active")
    if state == "running":
        state = "active"
    cap = block.get("lines_cap", block.get("lines", policy.get("hold_lines", policy.get("max_lines"))))
    if cap is None and summary:
        hit = re.search(r"(?:^|·)\s*lines\s+(\d+)", str(summary))
        cap = int(hit[1]) if hit else None
    return {"state": state, "closed_families": sorted(family_words(closed)), "role_seats": seats,
            "extra_seats": extra, "lines_cap": cap, "line_summary": summary}


# @beacon[
#   id=engine-alloc@import_legacy,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=One-time idempotent policy and look import with a write-free dry run. Reject malformed active YAML loudly and never overwrite an existing SQLite policy or look; steady-state readers never call this cutover.,
# ]
def import_legacy(store, *, programs, state_json_path, dry_run=True):
    """Programs supply already-read legacy notes; only this explicit cutover reads the legacy look file."""
    report = {"dry_run": bool(dry_run), "policies": [], "looks": [], "skipped": [], "errors": []}
    policies, looks = [], []
    for entry in programs:
        if not isinstance(entry, dict):
            report["errors"].append("legacy program entry is not a mapping")
            continue
        if entry.get("status") == "sealed" or entry.get("active") is False:
            continue
        try:
            program = canonical_program(entry.get("program") or entry.get("handle"))
            if read_policy(store, program):
                report["skipped"].append(program)
                continue
            if entry.get("error"):
                raise ValueError(entry["error"])
            policy = _legacy_policy(entry)
            # Validate in memory through the same sole-writer codecs without touching this store.
            from ..store import Store
            with Store.memory() as probe:
                Allocator(probe).set_policy(program, **policy, source="seed", updated_by="import-legacy")
            policies.append((program, policy))
            report["policies"].append(program)
        except (ValueError, TypeError, StoreError) as error:
            report["errors"].append(f"{entry.get('program') or entry.get('handle')}: {error}")
        except Exception as error:  # YAML parser exceptions are explicit cutover errors.
            report["errors"].append(f"{entry.get('program') or entry.get('handle')}: {error}")
    try:
        path = Path(state_json_path) if state_json_path else None
        state = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
        global_rule = state.get("rule") or {}
        if global_rule or state.get("hard_accounts"):
            looks.append(("*", {"hard_accounts": state.get("hard_accounts") or global_rule.get("hard") or [],
                                "closed_routes": global_rule.get("closed_routes") or {},
                                "watch_accounts": global_rule.get("watch") or [],
                                "look_at": state.get("last_look_at") or state.get("at") or
                                           state.get("updated_at") or time.time()}))
        for program, entry in (state.get("programs") or {}).items():
            rule = entry.get("rule") or {}
            looks.append(("program:" + canonical_program(program),
                          {"hard_accounts": rule.get("hard") or [], "closed_routes": rule.get("closed_routes") or {},
                           "watch_accounts": rule.get("watch") or [],
                           "look_at": state.get("last_look_at") or state.get("at") or
                                      state.get("updated_at") or time.time()}))
        for scope, look in looks:
            if isinstance(look["look_at"], str):
                from datetime import datetime
                look["look_at"] = datetime.fromisoformat(look["look_at"].replace("Z", "+00:00")).timestamp()
            look["look_at"] = _number(look["look_at"], "legacy look_at")
            _strings(look["hard_accounts"], "hard_accounts")
            _strings(look["watch_accounts"], "watch_accounts")
            _routes(look["closed_routes"])
            report["looks"].append(scope)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        report["errors"].append(f"legacy look: {error}")
    if not dry_run and not report["errors"]:
        writer = Allocator(store)
        for program, policy in policies:
            try:
                writer.set_policy(program, **policy, source="seed", updated_by="import-legacy", expect_version=0)
            except ConflictError:
                report["skipped"].append(program)
        for scope, look in looks:
            try:
                writer.record_look(scope, **look, expect_version=0)
            except ConflictError:
                report["skipped"].append(scope)
    return report
