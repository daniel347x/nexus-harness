"""The series relay's sole writer and read surface (v2): ``RelayStore`` over the sixteen ``relay_*`` tables.

What a caller learns:

- ``RelayStore(store, *, clock=time.time)``: sole CAS writer of the sixteen ``relay_*`` tables. Every mutation runs
  inside ONE ``store.write("relay")`` transaction using ``tx.execute(...)`` exclusively (zero ``self.store.read()``
  inside a write transaction, zero event emissions, zero ``relay_meta`` cutover gate, zero legacy ``owner_*`` fields).
- ``create_series`` writes ``record_format = 3`` only (refusing formats 1/2 with ``RelayLegacyFormat``).
  ``resume_series`` and ``apply_resume`` refuse format-1/2 series with ``RelayLegacyFormat`` while terminal format-1/2
  rows remain readable in ``get_series`` / ``list_series`` / ``load_series_snapshot``.
- Stage CAS mutators (``attach_stage_session``, ``record_stage_back``, ``mark_stage_failed``, ``bump_stage_attempt``)
  own crash-traced ``m1_message_id`` / ``back_message_id`` attachment for ``oc.sh relay step`` (U8-P6).
- The two renderers (``render_series_report_markdown``, ``render_leg_markdown``) are pure one-way: text from rows,
  never a Workflowy call and never a write.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..store import Store, StoreError
from .schema import (
    AUDIT_ROLES,
    CHECK_PHASES,
    CHECK_POLICIES,
    CHECK_VERDICTS,
    CONFIDENCES,
    FINDER_STATES,
    FLAGS,
    HANDUP_LEG_STATUSES,
    LANDINGS,
    LEG_PHASES,
    LEG_STATUSES,
    OUTCOME_CODES,
    OUTCOME_LANDING_STOPS,
    PIECE_STATES,
    REF_KINDS,
    ROLES,
    SERIES_STATES,
    SEVERITIES,
    TEST_SCOPES,
    WORK_ORDER_STATUSES,
    canon_ap,
    canon_handle as _handle,
    ensure,
    normalize_confidence,
    normalize_role,
    normalize_verdict,
    validate_piece_risk_route,
)

_UNSET = object()

_STAGE_TABLES: dict[str, tuple[str, str]] = {
    "leg": ("relay_legs", "leg_num"),
    "piece_check": ("relay_piece_checks", "check_id"),
    "audit": ("relay_audits", "audit_id"),
}


class RelayError(StoreError):
    """The base of every ``engine.relay`` failure: the series relay's domain error, said plainly."""


class RelayConflict(RelayError):
    """A compare-and-set version mismatch or an illegal transition: the enclosing transaction rolls back."""

    code = "conflict"


class RelayNotFound(RelayError, LookupError):
    """A series, piece, leg, check or audit that does not exist."""

    code = "not_found"


class RelayInvalidRecord(RelayError, ValueError):
    """A malformed handle, enum, timestamp or JSON payload; raised before any transaction opens."""

    code = "invalid_record"


class RelayLegacyFormat(RelayInvalidRecord):
    """A format-1 or format-2 series is read-only history and refused for creation, step, or resume."""

    code = "legacy_format"


def _dump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise RelayInvalidRecord(f"value is not finite JSON: {error}") from None


def _text(value: Any, what: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip():
        raise RelayInvalidRecord(f"{what} is a non-empty string, not {value!r}")
    return value


def _epoch(value: Any, what: str, *, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise RelayInvalidRecord(f"{what} is epoch seconds, not {value!r}")
    return float(value)


def _enum(value: Any, what: str, allowed: Sequence[str]) -> str:
    if value not in allowed:
        raise RelayInvalidRecord(f"{what} is one of {', '.join(allowed)}, not {value!r}")
    return str(value)


def _flag(value: Any) -> int:
    return 1 if value else 0


def _strings(value: Any, what: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise RelayInvalidRecord(f"{what} is a sequence of strings, not {value!r}")
    items = list(value)
    for item in items:
        if not isinstance(item, str):
            raise RelayInvalidRecord(f"{what} holds only strings, not {item!r}")
    return items


def _session_set(session_id: Any, own_sessions: Any) -> list[str]:
    """The leg's every session, deduplicated in order: the current one first, then the prior list."""
    ordered: list[str] = []
    for candidate in ([session_id] if session_id else []) + _strings(own_sessions, "own_sessions"):
        if candidate and candidate not in ordered:
            ordered.append(candidate)
    return ordered


def _integer(value: Any, what: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise RelayInvalidRecord(f"{what} is a whole number >= {minimum}, not {value!r}")
    return value


def _after_keyset(value: Any) -> tuple[float, str] | None:
    if value is None:
        return None
    if not isinstance(value, tuple) or len(value) != 2:
        raise RelayInvalidRecord(f"after must be a (timestamp, id) 2-tuple, not {value!r}")
    ts = _epoch(value[0], "after[0]")
    key = value[1]
    if not isinstance(key, str):
        raise RelayInvalidRecord(f"after[1] must be a string, not {key!r}")
    assert ts is not None
    return (ts, key)


def _done_when(value: Any) -> list:
    """Validate both string items and the live typed acceptance item grammar."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise RelayInvalidRecord("done_when must be a list")
    result = []
    for item in value:
        if isinstance(item, str):
            result.append(item)
            continue
        if not isinstance(item, Mapping):
            raise RelayInvalidRecord("done_when items must be strings or typed objects")
        kind = _enum(item.get("kind"), "done_when kind", ("test", "check", "review"))
        _text(item.get("id"), "done_when id")
        allowed = {"id", "kind", "text"} if kind == "review" else {"id", "kind", "run", "expect"}
        if set(item) - allowed:
            raise RelayInvalidRecord("done_when contains unknown keys")
        if kind == "review":
            _text(item.get("text"), "done_when text")
        else:
            _text(item.get("run"), "done_when run")
            expect = item.get("expect")
            if not isinstance(expect, Mapping) or not expect or set(expect) - {
                "exit", "stdout_contains", "stdout_equals"
            }:
                raise RelayInvalidRecord("done_when expect has invalid keys or type")
            for key, val in expect.items():
                if key == "exit":
                    if isinstance(val, bool) or not isinstance(val, int):
                        raise RelayInvalidRecord("done_when expect exit must be an integer")
                elif not isinstance(val, str):
                    raise RelayInvalidRecord(f"done_when expect {key} must be a string")
        result.append(dict(item))
    _dump(result)
    return result


def _decoded(row: Mapping[str, Any]) -> dict:
    """Keep stored columns intact while exposing whole-value typed JSON fields."""
    result = dict(row)
    for key, value in row.items():
        if key.endswith("_json"):
            result[key[:-5]] = json.loads(value) if value is not None else None
    return result


def _insert(tx, table: str, row: Mapping[str, Any], *, keys: Sequence[str] = ()) -> None:
    columns = tuple(row)
    sql = f"INSERT INTO {table}({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"
    if keys:
        updates = [f"{column}=excluded.{column}" for column in columns if column not in keys]
        sql += f" ON CONFLICT({', '.join(keys)}) DO UPDATE SET " + ", ".join(updates)
    tx.execute(sql, tuple(row.values()))


def _update(tx, table: str, keys: Mapping[str, Any], values: Mapping[str, Any], *, version: bool = False) -> None:
    sets = [f"{key} = ?" for key in values]
    if version:
        sets.append("version = version + 1")
    if sets:
        tx.execute(
            f"UPDATE {table} SET {', '.join(sets)} WHERE "
            + " AND ".join(f"{key} = ?" for key in keys),
            (*values.values(), *keys.values()),
        )


def _require_format_3(row: Mapping[str, Any], series: str) -> None:
    fmt = row.get("record_format")
    if fmt != 3:
        raise RelayLegacyFormat(
            f"legacy_format: series {series} has record_format={fmt}; format-1/2 series are read-only history"
        )


_HANDLE_COLUMNS = frozenset({
    "socket_ap", "evidence_home_ap", "prescreen_ap", "prescreen_open_handle", "report_ap", "report_detail_ap",
    "interim_report_ap", "audit_finder_socket_ap", "audit_adjudicator_socket_ap", "audit_verdict_socket_ap",
    "audit_deferred_report_ap", "audit_superseded_by_ap", "audit_covered_by_report_ap", "reopened_check_ap",
    "application_ap", "check_ap",
})
_BOOL_COLUMNS = frozenset({
    "cancel_requested", "clean", "overlap_enabled", "round_mode", "piece_check_armed", "audit_deferred_flag",
    "audit_finder_slot_done", "audit_adjudicator_slot_done", "audit_slots_filled", "audit_complete", "interim_consumed",
    "credited", "has_series_result", "result_complete", "summary_written", "abandoned",
    "active", "transitioned", "restarted", "followup_sent", "observation_published", "slot_filled", "step_up_pending",
})
_COUNTS = frozenset({
    "agent_index", "facts_calls", "evidence_bytes", "audit_work_order_count", "spills",
    "reopen_count", "size_calls", "size_land_by",
})
_ENUM_COLUMNS = {
    ("relay_series", "state"): SERIES_STATES,
    ("relay_series", "plan_push"): ("required", "none"),
    ("relay_series", "lump_mode"): ("first", "second"),
    ("relay_series", "audit_status"): ("none", "running", "deferred", "GO", "AMEND", "NO-GO"),
    ("relay_series", "audit_confidence"): CONFIDENCES,
    ("relay_series", "audit_partial_role"): AUDIT_ROLES,
    ("relay_series", "closing_code"): OUTCOME_CODES,
    ("relay_legs", "phase"): LEG_PHASES,
    ("relay_legs", "status"): LEG_STATUSES,
    ("relay_legs", "back_phase"): ("prepared", "waiting", "refused", "landed"),
    ("relay_piece_checks", "phase"): CHECK_PHASES,
    ("relay_piece_checks", "kind"): ("build", "repair"),
    ("relay_piece_checks", "verdict"): CHECK_VERDICTS,
    ("relay_piece_checks", "action"): ("release", "reopen", "escalate", "not_applied"),
    ("relay_audits", "slot_phase"): ("prepared", "starting", "refused", "running", "done"),
    ("relay_evaluations", "status"): ("pending", "completed", "abandoned"),
    ("relay_evaluations", "result_action"): ("continue", "step_up", "back", "stop"),
}


def _fields(table: str, fields: Mapping[str, Any]) -> dict:
    """Prepare the explicit fields of a domain method; omitted and explicit NULL remain distinct."""
    values = {}
    for key, value in fields.items():
        if value is _UNSET:
            continue
        if value is not None:
            if key in _HANDLE_COLUMNS:
                value = _handle(value)
            elif key.endswith("_ap"):
                value = canon_ap(value)
            elif key == "role":
                value = normalize_role(value)
            elif (table, key) in _ENUM_COLUMNS:
                allowed = _ENUM_COLUMNS[(table, key)]
                if isinstance(value, bool) or value not in allowed:
                    raise RelayInvalidRecord(f"{key} has invalid value {value!r}")
            elif key in _BOOL_COLUMNS:
                if not isinstance(value, (bool, int)) or value not in (True, False, 0, 1):
                    raise RelayInvalidRecord(f"{key} must be a boolean")
                value = int(value)
            elif key in _COUNTS:
                value = _integer(value, key)
            elif key in ("series_num", "leg_cap", "check_num", "evaluation_num", "leg_num",
                         "attempt_num", "m1_message_id", "back_message_id"):
                value = _integer(value, key, 1)
            elif key in ("exit_code", "code"):
                if isinstance(value, bool) or not isinstance(value, int):
                    raise RelayInvalidRecord(f"{key} must be an integer")
            elif key.endswith("_json"):
                value = _dump(value)
            elif key.endswith("_at") and key != "facts_refreshed_at":
                value = _epoch(value, key)
            elif key in ("landing_stop", "stop_landing_stop"):
                value = _enum(value, key, OUTCOME_LANDING_STOPS)
            elif key in ("ledger_status", "git_status", "receipts_status",
                         "initial_git_status", "acceptance_baseline_status"):
                value = _enum(value, key, ("available", "unknown", "n/a"))
            elif key in ("branch", "base_sha", "head_sha"):
                value = _text(value, key)
            elif key == "facts_refreshed_at" and not isinstance(value, str):
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    raise RelayInvalidRecord(f"{key} must be text or a finite number")
                value = str(value)
            elif not isinstance(value, str):
                raise RelayInvalidRecord(f"{key} must be text")
        values[key] = value
    return values


# @beacon[
#   id=engine-relay@RelayStore,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Sole v2 typed CAS writer for the 16 relay_* tables with zero relay_meta/owner/tx.event/out-of-tx reads, enforcing record_format=3 on create/resume and providing crash-traced stage M1/BACK CAS mutators for oc.sh relay step.,
# ]
class RelayStore:
    """Sole v2 typed CAS writer for the 16 relay_* tables, with batched relay domain readers."""

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock
        if not getattr(store, "read_only", False):
            ensure(store)

    # ------------------------------------------------------------------ readers (static, zero writes)

    @staticmethod
    def get_series(store: Store, series_ap: str) -> dict | None:
        rows = store.read("SELECT * FROM relay_series WHERE series_ap = ?", (canon_ap(series_ap),))
        return dict(rows[0]) if rows else None

    @staticmethod
    def list_series(
        store: Store,
        *,
        series_ap: str | None = None,
        program_ap: str | None = None,
        state: str | None = None,
        limit: int | None = 20,
        after: tuple[float, str] | None = None,
    ) -> list[dict]:
        sql = "SELECT * FROM relay_series"
        where: list[str] = []
        args: list[Any] = []
        if series_ap is not None:
            where.append("series_ap = ?")
            args.append(canon_ap(series_ap))
        if program_ap is not None:
            where.append("program_ap = ?")
            args.append(canon_ap(program_ap))
        if state is not None:
            where.append("state = ?")
            args.append(_enum(state, "state", SERIES_STATES))
        keyset = _after_keyset(after)
        if keyset is not None:
            where.append("(updated_at < ? OR (updated_at = ? AND series_ap > ?))")
            args.extend((keyset[0], keyset[0], keyset[1]))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, series_ap ASC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(_integer(limit, "limit", 1))
        return [dict(row) for row in store.read(sql, args)]

    @staticmethod
    def list_legs(store: Store, series_ap: str) -> list[dict]:
        return [dict(row) for row in store.read(
            "SELECT * FROM relay_legs WHERE series_ap = ? ORDER BY leg_num", (canon_ap(series_ap),))]

    @staticmethod
    def list_audits(store: Store, series_ap: str) -> list[dict]:
        return [dict(row) for row in store.read(
            "SELECT * FROM relay_audits WHERE series_ap = ? ORDER BY started_at, audit_id", (canon_ap(series_ap),))]

    @staticmethod
    def _list_rows(
        store,
        table,
        series_ap,
        *,
        order,
        filters=None,
        extra_where: str | None = None,
        extra_args: Sequence[Any] = (),
        limit: int | None = None,
    ) -> list[dict]:
        keys = {"series_ap": canon_ap(series_ap)}
        keys.update({key: value for key, value in (filters or {}).items() if value is not None})
        where = [f"{key} = ?" for key in keys]
        args = list(keys.values())
        if extra_where is not None:
            where.append(extra_where)
            args.extend(extra_args)
        sql = f"SELECT * FROM {table} WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order}"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(_integer(limit, "limit", 1))
        return [_decoded(dict(row)) for row in store.read(sql, args)]

    @staticmethod
    def list_standing_lines(store, series_ap) -> list[dict]:
        return RelayStore._list_rows(store, "relay_standing_lines", series_ap, order="ordinal, line_id")

    @staticmethod
    def list_pieces(store, series_ap) -> list[dict]:
        """All plan rows, including retired historical pieces; scheduling owns its active-plan filter."""
        return RelayStore._list_rows(store, "relay_pieces", series_ap, order="ordinal, piece_id")

    @staticmethod
    def list_leg_attempts(store, series_ap, *, leg_num=None) -> list[dict]:
        return RelayStore._list_rows(store, "relay_leg_attempts", series_ap, order="leg_num, attempt_num",
                                     filters={"leg_num": leg_num})

    @staticmethod
    def list_unstarted_legs(store, series_ap) -> list[dict]:
        return RelayStore._list_rows(store, "relay_unstarted_legs", series_ap, order="seq")

    @staticmethod
    def list_handups(store, series_ap, *, leg_num=None) -> list[dict]:
        items = RelayStore._list_rows(store, "relay_leg_handups", series_ap, order="leg_num, attempt",
                                      filters={"leg_num": leg_num})
        refs = RelayStore._list_rows(store, "relay_leg_refs", series_ap, order="leg_num, attempt, seq",
                                     filters={"leg_num": leg_num})
        by_handup = {}
        for ref in refs:
            by_handup.setdefault((ref["leg_num"], ref["attempt"]), []).append(ref)
        for item in items:
            item["refs"] = by_handup.get((item["leg_num"], item["attempt"]), [])
        return items

    @staticmethod
    def list_evaluations(store, series_ap, *, leg_num=None) -> list[dict]:
        return RelayStore._list_rows(store, "relay_evaluations", series_ap, order="leg_num, evaluation_num",
                                     filters={"leg_num": leg_num})

    @staticmethod
    def get_piece_check_phase(store, series_ap) -> dict | None:
        rows = RelayStore._list_rows(store, "relay_piece_check_phases", series_ap, order="series_ap")
        return rows[0] if rows else None

    @staticmethod
    def list_piece_checks(store, series_ap, *, piece_id=None, leg_num=None) -> list[dict]:
        return RelayStore._list_rows(store, "relay_piece_checks", series_ap, order="opened_at, check_id",
                                     filters={"piece_id": piece_id, "leg_num": leg_num})

    @staticmethod
    def list_work_order_items(store, series_ap, *, audit_id=None) -> list[dict]:
        return RelayStore._list_rows(store, "relay_work_order_items", series_ap, order="audit_id, item_id",
                                     filters={"audit_id": audit_id})

    @staticmethod
    def list_test_runs(
        store,
        series_ap,
        *,
        leg_num=None,
        scope_kind=None,
        limit: int | None = 20,
        after: tuple[float, str] | None = None,
    ) -> list[dict]:
        if scope_kind is not None:
            _enum(scope_kind, "scope_kind", TEST_SCOPES)
        keyset = _after_keyset(after)
        extra_where = "(recorded_at < ? OR (recorded_at = ? AND run_id > ?))" if keyset is not None else None
        extra_args = (keyset[0], keyset[0], keyset[1]) if keyset is not None else ()
        return RelayStore._list_rows(
            store,
            "relay_test_runs",
            series_ap,
            order="recorded_at DESC, run_id ASC",
            filters={"leg_num": leg_num, "scope_kind": scope_kind},
            extra_where=extra_where,
            extra_args=extra_args,
            limit=limit,
        )

    @staticmethod
    def list_acceptance_recordings(store, series_ap) -> list[dict]:
        rows = RelayStore._list_rows(store, "relay_acceptance_recordings", series_ap, order="seq")
        for row in rows:
            def digest(value):
                return value.get("sha256") if isinstance(value, dict) else value
            row["path_changes"] = [{"path": path, "old_sha256": digest(row["before"].get(path)),
                                    "new_sha256": digest(row["after"].get(path))} for path in row["paths"]]
        return rows

    @staticmethod
    def list_series_orders(store, series_ap, *, order_kind=None, leg_num=None) -> list[dict]:
        return RelayStore._list_rows(store, "relay_series_orders", series_ap, order="seq",
                                     filters={"order_kind": order_kind, "leg_num": leg_num})

    # @beacon[
    #   id=engine-relay@RelayStore.load_series_snapshot,
    #   slice_labels=opc-relay-series,opc-engine,
    #   kind=ast,
    #   comment=Read all 16 v2 typed relay tables in one consistent snapshot with one depth-bounded recursive lump walk and one batched SELECT per table; statement count never scales with rows or chain length.,
    # ]
    @staticmethod
    def load_series_snapshot(store, series_ap, *, include_lumped=False) -> dict:
        """One consistent graph, one recursive lump walk and one batched SELECT per physical domain table."""
        series = canon_ap(series_ap)
        tables = {
            "series_rows": ("relay_series", "series_ap"),
            "standing_lines": ("relay_standing_lines", "ordinal, line_id"),
            "pieces": ("relay_pieces", "ordinal, piece_id"),
            "legs": ("relay_legs", "leg_num"),
            "leg_attempts": ("relay_leg_attempts", "leg_num, attempt_num"),
            "unstarted_legs": ("relay_unstarted_legs", "seq"),
            "handups": ("relay_leg_handups", "leg_num, attempt"),
            "leg_refs": ("relay_leg_refs", "leg_num, attempt, seq"),
            "evaluations": ("relay_evaluations", "leg_num, evaluation_num"),
            "piece_check_phases": ("relay_piece_check_phases", "series_ap"),
            "piece_checks": ("relay_piece_checks", "opened_at, check_id"),
            "audits": ("relay_audits", "started_at, audit_id"),
            "work_order_items": ("relay_work_order_items", "audit_id, item_id"),
            "test_runs": ("relay_test_runs", "recorded_at, run_id"),
            "acceptance_recordings": ("relay_acceptance_recordings", "seq"),
            "series_orders": ("relay_series_orders", "seq"),
        }
        with store.read_snapshot() as snapshot:
            ancestors = snapshot.read(
                "WITH RECURSIVE chain(series_ap, lump_with_ap, depth) AS ("
                "SELECT series_ap, lump_with_ap, 0 FROM relay_series WHERE series_ap = ? UNION ALL "
                "SELECT s.series_ap, s.lump_with_ap, chain.depth + 1 FROM relay_series s JOIN chain "
                "ON s.series_ap = chain.lump_with_ap WHERE ? AND chain.depth < 32) "
                "SELECT series_ap FROM chain ORDER BY depth DESC", (series, int(bool(include_lumped))))
            aps = list(dict.fromkeys(row["series_ap"] for row in ancestors))
            placeholders = ", ".join("?" for _ in aps) or "NULL"
            result = {"series_aps": aps}
            for key, (table, order) in tables.items():
                result[key] = [_decoded(dict(row)) for row in snapshot.read(
                    f"SELECT * FROM {table} WHERE series_ap IN ({placeholders}) ORDER BY series_ap, {order}", aps)]
        roots = {row["series_ap"]: row for row in result["series_rows"]}
        result["series_rows"] = [roots[ap] for ap in aps]
        result["series"] = roots.get(series)
        grouped = {}
        for ref in result["leg_refs"]:
            grouped.setdefault((ref["series_ap"], ref["leg_num"], ref["attempt"]), []).append(ref)
        for handup in result["handups"]:
            handup["refs"] = grouped.get((handup["series_ap"], handup["leg_num"], handup["attempt"]), [])
        result["piece_check_phase"] = next((row for row in result["piece_check_phases"]
                                            if row["series_ap"] == series), None)
        return result

    # ------------------------------------------------------------------ the series root

    def create_series(self, series_ap: str, *, program_ap: str, standing_prompt_ap: str,
                      standing_prompt_sha256: str, worktree_path: str, scratch_path: str | None = None,
                      branch: str | None = None, base_sha: str | None = None, head_sha: str | None = None,
                      unit_ap: str | None = None,
                      lump_with_ap: str | None = None, record_format: int = 3, state: str = "running",
                      evidence_home_ap: str | None = None,
                      config: Mapping[str, Any] | None = None, standing_lines: Sequence[Mapping[str, Any]] = (),
                      pieces: Sequence[Mapping[str, Any]] = (), started_at: float | None = None,
                      series_num: int = 1, clause_ap: str | None = None, first_header=None,
                      credited_head_sha: str | None = None, plan_series=None, options=None, cast=None,
                      audit_sockets=None, piece_check=None, initial_git=None, acceptance_baseline=None,
                      acceptance_recordings=(), initial_leg=None) -> dict:
        """Commit a format-3 series root, its typed plan, acceptance recordings, and initial leg in one tx."""
        series = canon_ap(series_ap)
        program = canon_ap(program_ap)
        prompt_ap = canon_ap(standing_prompt_ap)
        unit = _text(unit_ap, "unit_ap").strip() if unit_ap is not None else None
        lump = canon_ap(lump_with_ap) if lump_with_ap is not None else None
        home = _handle(evidence_home_ap) if evidence_home_ap is not None else None
        if isinstance(record_format, bool) or not isinstance(record_format, int):
            raise RelayInvalidRecord(f"record_format must be 3, not {record_format!r}")
        if record_format in (1, 2):
            raise RelayLegacyFormat(
                f"legacy_format: record_format={record_format} is retired; only format 3 may be created"
            )
        if record_format != 3:
            raise RelayInvalidRecord(f"record_format must be 3, not {record_format!r}")
        state = _enum(state, "state", SERIES_STATES)
        digest = _text(standing_prompt_sha256, "standing_prompt_sha256")
        worktree = _text(worktree_path, "worktree_path")
        if scratch_path is not None and not isinstance(scratch_path, str):
            raise RelayInvalidRecord("scratch_path must be a string or null")
        scratch = scratch_path
        branch = _text(branch, "branch", optional=True)
        base = _text(base_sha, "base_sha", optional=True)
        head = _text(head_sha, "head_sha", optional=True)
        start = self.clock() if started_at is None else _epoch(started_at, "started_at")
        try:
            config_json = _dump(dict(config or {}))
        except (TypeError, ValueError) as error:
            raise RelayInvalidRecord(f"config is JSON-serializable ({error})") from None
        lines = [self._standing_line_row(index, line) for index, line in enumerate(standing_lines, 1)]
        plan = [self._piece_row(index, piece) for index, piece in enumerate(pieces, 1)]
        extra = self._creation_fields(series_num=series_num, clause_ap=clause_ap, first_header=first_header,
                                      credited_head_sha=credited_head_sha, plan_series=plan_series, options=options,
                                      cast=cast, audit_sockets=audit_sockets, piece_check=piece_check,
                                      initial_git=initial_git, acceptance_baseline=acceptance_baseline)
        if scratch_path is not None:
            extra["scratch_path"] = scratch
        recordings = [self._acceptance_row(item, start) for item in acceptance_recordings]
        leg = self._initial_leg_row(initial_leg, start) if initial_leg is not None else None
        with self.store.write("relay") as tx:
            if tx.execute("SELECT 1 FROM relay_series WHERE series_ap = ?", (series,)).fetchone():
                raise RelayConflict(f"series {series} already exists")
            if lump is not None and not tx.execute(
                "SELECT 1 FROM relay_series WHERE series_ap = ?", (lump,)
            ).fetchone():
                raise RelayInvalidRecord(f"lumped prior series {lump} does not exist")
            _insert(tx, "relay_series", {
                "series_ap": series, "program_ap": program, "unit_ap": unit, "standing_prompt_ap": prompt_ap,
                "standing_prompt_sha256": digest, "worktree_path": worktree, "scratch_path": scratch,
                "branch": branch, "base_sha": base, "head_sha": head, "lump_with_ap": lump,
                "record_format": 3, "state": state, "evidence_home_ap": home, "config_json": config_json,
                "started_at": start, "updated_at": start, **extra})
            for line in lines:
                tx.execute(
                    "INSERT INTO relay_standing_lines(series_ap, line_id, ordinal, binding, text, active) "
                    "VALUES (?,?,?,?,?,?)",
                    (series, line["line_id"], line["ordinal"], line["binding"], line["text"], line["active"]))
            for piece in plan:
                _insert(tx, "relay_pieces", {"series_ap": series, **self._piece_columns(piece)})
            for seq, recording in enumerate(recordings, 1):
                _insert(tx, "relay_acceptance_recordings", {"series_ap": series, "seq": seq, **recording})
            if leg is not None:
                _insert(tx, "relay_legs", {"series_ap": series, **leg})
            return self._tx_series_row(tx, series)

    def finish_series(self, series_ap: str, *, state: str = "series_done", outcome_code: int, outcome_reason: str,
                      outcome_detail: str | None = "", outcome_landing_stop: str | None = None,
                      stop_reason: str | None = None, report_ap: str | None = None, report_error: str | None = None,
                      finished_at: float | None = None, expected_version: int | None = None) -> dict:
        """The terminal outcome: state, ``outcome_*``, and report in ONE transaction."""
        series = canon_ap(series_ap)
        state = _enum(state, "state", SERIES_STATES)
        if isinstance(outcome_code, bool) or outcome_code not in OUTCOME_CODES:
            raise RelayInvalidRecord(f"outcome_code is one of {', '.join(map(str, OUTCOME_CODES))}, "
                                     f"not {outcome_code!r}")
        reason = _text(outcome_reason, "outcome_reason")
        detail = None if outcome_detail is None else str(outcome_detail)
        landing = None if outcome_landing_stop is None else _enum(
            outcome_landing_stop, "outcome_landing_stop", OUTCOME_LANDING_STOPS)
        report = _handle(report_ap) if report_ap is not None else None
        now = _epoch(finished_at, "finished_at") if finished_at is not None else self.clock()
        with self.store.write("relay") as tx:
            row = self._tx_series_row(tx, series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET state = ?, outcome_code = ?, outcome_reason = ?, outcome_detail = ?, "
                "outcome_landing_stop = ?, stop_reason = ?, report_ap = ?, report_error = ?, finished_at = ?, "
                "updated_at = ?, version = version + 1 WHERE series_ap = ?",
                (state, int(outcome_code), reason, detail, landing, stop_reason, report, report_error, now, now,
                 series))
            return self._tx_series_row(tx, series)

    def resume_series(self, series_ap: str, *, state: str = "running",
                      head_sha: str | None = None, now: float | None = None,
                      expected_version: int | None = None, ruling_ap=_UNSET) -> dict:
        """Clear terminal fields and keep ``finished_at`` as the prior stop; refuses legacy format-1/2 series."""
        series = canon_ap(series_ap)
        state = _enum(state, "state", SERIES_STATES)
        head = None if head_sha is None else _text(head_sha, "head_sha")
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            row = self._tx_series_row(tx, series)
            _require_format_3(row, series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET state = ?, outcome_code = NULL, outcome_reason = NULL, "
                "outcome_detail = NULL, outcome_landing_stop = NULL, report_ap = NULL, report_error = NULL, "
                "step_up_unavailable_detail = NULL, step_up_unavailable_agents_json = NULL, cancel_requested = 0, "
                "stop_reason = NULL, head_sha = COALESCE(?, head_sha), updated_at = ?, version = version + 1 "
                "WHERE series_ap = ?",
                (state, head, stamp, series))
            if ruling_ap is not _UNSET:
                _update(tx, "relay_series", {"series_ap": series},
                        {"ruling_ap": canon_ap(ruling_ap) if ruling_ap is not None else None})
            return self._tx_series_row(tx, series)

    def set_interim_return(self, series_ap: str, *, reason: str = "audit_running", report_ap: str | None = None,
                           consumed: bool = False, now: float | None = None,
                           expected_version: int | None = None) -> dict:
        """The interim return: its reason, its report, and whether it was consumed."""
        series = canon_ap(series_ap)
        why = _text(reason, "reason")
        report = _handle(report_ap) if report_ap is not None else None
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            row = self._tx_series_row(tx, series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET interim_outcome_reason = ?, interim_report_ap = ?, interim_consumed = ?, "
                "updated_at = ?, version = version + 1 WHERE series_ap = ?",
                (why, report, _flag(consumed), stamp, series))
            return self._tx_series_row(tx, series)

    def consume_interim_return(self, series_ap: str, *, now: float | None = None,
                               expected_version: int | None = None) -> dict:
        """Flip ``interim_consumed`` to 1 atomically under series CAS."""
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            row = self._tx_series_row(tx, series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET interim_consumed = 1, updated_at = ?, version = version + 1 "
                "WHERE series_ap = ?", (stamp, series))
            return self._tx_series_row(tx, series)

    # ------------------------------------------------------------------ crash-traced stage CAS mutators (U8-P6)

    # @beacon[
    #   id=engine-relay@RelayStore.attach_stage_session,
    #   slice_labels=opc-relay-series,opc-engine,
    #   kind=ast,
    #   comment=Compare-and-set attach of M1's stored target session and M1 message id onto a leg, piece check, or audit stage row (WHERE session_id IS NULL OR session_id = M1.to) inside one write tx.,
    # ]
    def attach_stage_session(
        self,
        series_ap: str,
        *,
        stage_kind: str,
        stage_key: int | str,
        attempt_num: int,
        session_id: str,
        m1_message_id: int,
        agent: str | None = None,
        now: float | None = None,
    ) -> tuple[dict, bool]:
        """CAS-attach M1's stored target session onto a stage row; returns ``(row, attached)``."""
        if stage_kind not in _STAGE_TABLES:
            raise RelayInvalidRecord(f"stage_kind must be one of {', '.join(_STAGE_TABLES)}, not {stage_kind!r}")
        series = canon_ap(series_ap)
        attempt = _integer(attempt_num, "attempt_num", 1)
        sid = _text(session_id, "session_id")
        mid = _integer(m1_message_id, "m1_message_id", 1)
        agent_val = _text(agent, "agent", optional=True)
        stamp = self.clock() if now is None else _epoch(now, "now")
        table, key_col = _STAGE_TABLES[stage_kind]
        key_val = _integer(stage_key, "leg_num", 1) if stage_kind == "leg" else _text(stage_key, key_col)

        with self.store.write("relay") as tx:
            root = self._tx_series_row(tx, series)
            _require_format_3(root, series)
            current = self._tx_domain_row(tx, table, series, {key_col: key_val})
            if stage_kind == "leg":
                sessions = _session_set(sid, json.loads(current["own_sessions_json"]))
                cur = tx.execute(
                    "UPDATE relay_legs "
                    "SET session_id = ?, m1_message_id = ?, "
                    "status = CASE WHEN status IN ('prepared', 'starting') THEN 'running' ELSE status END, "
                    "agent = CASE WHEN ? IS NOT NULL THEN ? ELSE agent END, "
                    "own_sessions_json = ?, version = version + 1 "
                    "WHERE series_ap = ? AND leg_num = ? AND attempt_num = ? "
                    "AND (session_id IS NULL OR session_id = ?)",
                    (sid, mid, agent_val, agent_val, _dump(sessions), series, key_val, attempt, sid),
                )
            elif stage_kind == "piece_check":
                cur = tx.execute(
                    "UPDATE relay_piece_checks "
                    "SET session_id = ?, m1_message_id = ?, "
                    "phase = CASE WHEN phase IN ('open', 'prepared', 'captured') THEN 'running' ELSE phase END, "
                    "agent = CASE WHEN ? IS NOT NULL THEN ? ELSE agent END, "
                    "version = version + 1 "
                    "WHERE series_ap = ? AND check_id = ? AND attempt_num = ? "
                    "AND (session_id IS NULL OR session_id = ?)",
                    (sid, mid, agent_val, agent_val, series, key_val, attempt, sid),
                )
            else:
                cur = tx.execute(
                    "UPDATE relay_audits "
                    "SET session_id = ?, m1_message_id = ?, "
                    "slot_phase = CASE WHEN slot_phase IN ('prepared', 'starting') THEN 'running' ELSE slot_phase END, "
                    "agent = CASE WHEN ? IS NOT NULL THEN ? ELSE agent END, "
                    "version = version + 1 "
                    "WHERE series_ap = ? AND audit_id = ? AND attempt_num = ? "
                    "AND (session_id IS NULL OR session_id = ?)",
                    (sid, mid, agent_val, agent_val, series, key_val, attempt, sid),
                )
            attached = cur.rowcount == 1
            if attached:
                tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_domain_row(tx, table, series, {key_col: key_val}), attached

    # @beacon[
    #   id=engine-relay@RelayStore.record_stage_back,
    #   slice_labels=opc-relay-series,opc-engine,
    #   kind=ast,
    #   comment=Compare-and-set recording of the single BACK steer message id onto a stage row (WHERE back_message_id IS NULL) inside one write tx.,
    # ]
    def record_stage_back(
        self,
        series_ap: str,
        *,
        stage_kind: str,
        stage_key: int | str,
        attempt_num: int,
        back_message_id: int,
        reason: str | None = None,
        now: float | None = None,
    ) -> tuple[dict, bool]:
        """CAS-record ``back_message_id`` on a stage row where ``back_message_id IS NULL``."""
        if stage_kind not in _STAGE_TABLES:
            raise RelayInvalidRecord(f"stage_kind must be one of {', '.join(_STAGE_TABLES)}, not {stage_kind!r}")
        series = canon_ap(series_ap)
        attempt = _integer(attempt_num, "attempt_num", 1)
        bmid = _integer(back_message_id, "back_message_id", 1)
        reason_val = None if reason is None else str(reason)
        stamp = self.clock() if now is None else _epoch(now, "now")
        table, key_col = _STAGE_TABLES[stage_kind]
        key_val = _integer(stage_key, "leg_num", 1) if stage_kind == "leg" else _text(stage_key, key_col)

        with self.store.write("relay") as tx:
            root = self._tx_series_row(tx, series)
            _require_format_3(root, series)
            self._tx_domain_row(tx, table, series, {key_col: key_val})
            if stage_kind == "leg":
                cur = tx.execute(
                    "UPDATE relay_legs "
                    "SET back_message_id = ?, status = 'back', back_phase = 'waiting', "
                    "back_reason = COALESCE(?, back_reason), version = version + 1 "
                    "WHERE series_ap = ? AND leg_num = ? AND attempt_num = ? AND back_message_id IS NULL",
                    (bmid, reason_val, series, key_val, attempt),
                )
            elif stage_kind == "piece_check":
                cur = tx.execute(
                    "UPDATE relay_piece_checks "
                    "SET back_message_id = ?, phase = 'followup', followup_sent = 1, version = version + 1 "
                    "WHERE series_ap = ? AND check_id = ? AND attempt_num = ? AND back_message_id IS NULL",
                    (bmid, series, key_val, attempt),
                )
            else:
                cur = tx.execute(
                    "UPDATE relay_audits "
                    "SET back_message_id = ?, detail = COALESCE(?, detail), version = version + 1 "
                    "WHERE series_ap = ? AND audit_id = ? AND attempt_num = ? AND back_message_id IS NULL",
                    (bmid, reason_val, series, key_val, attempt),
                )
            recorded = cur.rowcount == 1
            if recorded:
                tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_domain_row(tx, table, series, {key_col: key_val}), recorded

    def mark_stage_failed(
        self,
        series_ap: str,
        *,
        stage_kind: str,
        stage_key: int | str,
        attempt_num: int,
        detail: str,
        now: float | None = None,
    ) -> dict:
        """Mark an active stage failed under attempt CAS and return control to the Conductor."""
        if stage_kind not in _STAGE_TABLES:
            raise RelayInvalidRecord(f"stage_kind must be one of {', '.join(_STAGE_TABLES)}, not {stage_kind!r}")
        series = canon_ap(series_ap)
        attempt = _integer(attempt_num, "attempt_num", 1)
        reason_text = _text(detail, "detail")
        stamp = self.clock() if now is None else _epoch(now, "now")
        table, key_col = _STAGE_TABLES[stage_kind]
        key_val = _integer(stage_key, "leg_num", 1) if stage_kind == "leg" else _text(stage_key, key_col)

        with self.store.write("relay") as tx:
            root = self._tx_series_row(tx, series)
            _require_format_3(root, series)
            current = self._tx_domain_row(tx, table, series, {key_col: key_val})
            if int(current["attempt_num"]) != attempt:
                raise RelayConflict(
                    f"{stage_kind} {key_val} attempt changed ({current['attempt_num']} != {attempt})"
                )
            if stage_kind == "leg":
                tx.execute(
                    "UPDATE relay_legs SET status = 'failed', start_error = ?, ended_at = ?, version = version + 1 "
                    "WHERE series_ap = ? AND leg_num = ?",
                    (reason_text, stamp, series, key_val),
                )
            elif stage_kind == "piece_check":
                tx.execute(
                    "UPDATE relay_piece_checks SET phase = 'failed', problem = ?, version = version + 1 "
                    "WHERE series_ap = ? AND check_id = ?",
                    (reason_text, series, key_val),
                )
            else:
                tx.execute(
                    "UPDATE relay_audits SET slot_phase = 'done', "
                    "finder_state = CASE WHEN role = 'finder' AND finder_state IS NULL THEN 'failed' ELSE finder_state END, "
                    "detail = ?, finished_at = ?, version = version + 1 "
                    "WHERE series_ap = ? AND audit_id = ?",
                    (reason_text, stamp, series, key_val),
                )
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_domain_row(tx, table, series, {key_col: key_val})

    def bump_stage_attempt(
        self,
        series_ap: str,
        *,
        stage_kind: str,
        stage_key: int | str,
        expected_attempt_num: int,
        now: float | None = None,
    ) -> dict:
        """Advance a stage to ``attempt_num + 1``, clearing ``session_id``/``m1_message_id``/``back_message_id``."""
        if stage_kind not in _STAGE_TABLES:
            raise RelayInvalidRecord(f"stage_kind must be one of {', '.join(_STAGE_TABLES)}, not {stage_kind!r}")
        series = canon_ap(series_ap)
        attempt = _integer(expected_attempt_num, "expected_attempt_num", 1)
        stamp = self.clock() if now is None else _epoch(now, "now")
        table, key_col = _STAGE_TABLES[stage_kind]
        key_val = _integer(stage_key, "leg_num", 1) if stage_kind == "leg" else _text(stage_key, key_col)

        with self.store.write("relay") as tx:
            root = self._tx_series_row(tx, series)
            _require_format_3(root, series)
            self._tx_domain_row(tx, table, series, {key_col: key_val})
            if stage_kind == "leg":
                cur = tx.execute(
                    "UPDATE relay_legs SET attempt_num = attempt_num + 1, session_id = NULL, m1_message_id = NULL, "
                    "back_message_id = NULL, status = 'prepared', version = version + 1 "
                    "WHERE series_ap = ? AND leg_num = ? AND attempt_num = ?",
                    (series, key_val, attempt),
                )
            elif stage_kind == "piece_check":
                cur = tx.execute(
                    "UPDATE relay_piece_checks SET attempt_num = attempt_num + 1, session_id = NULL, "
                    "m1_message_id = NULL, back_message_id = NULL, phase = 'captured', version = version + 1 "
                    "WHERE series_ap = ? AND check_id = ? AND attempt_num = ?",
                    (series, key_val, attempt),
                )
            else:
                cur = tx.execute(
                    "UPDATE relay_audits SET attempt_num = attempt_num + 1, session_id = NULL, "
                    "m1_message_id = NULL, back_message_id = NULL, slot_phase = 'prepared', version = version + 1 "
                    "WHERE series_ap = ? AND audit_id = ? AND attempt_num = ?",
                    (series, key_val, attempt),
                )
            if cur.rowcount != 1:
                raise RelayConflict(f"{stage_kind} {key_val} attempt changed under expected attempt {attempt}")
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_domain_row(tx, table, series, {key_col: key_val})

    # ------------------------------------------------------------------ typed series updates

    def request_cancel(self, series_ap, *, now=None, expected_version=None) -> dict:
        return self._mutate("relay_series", series_ap, {"cancel_requested": True},
                            expected_version=expected_version, now=now)

    def update_cast(self, series_ap, *, step_down=_UNSET, step_up=_UNSET, piece_check=_UNSET,
                    implementer=_UNSET, finder=_UNSET, adjudicator=_UNSET, now=None, expected_version=None) -> dict:
        cast = {name: value for name, value in (
            ("step_down", step_down), ("step_up", step_up), ("piece_check", piece_check), ("implementer", implementer),
            ("finder", finder), ("adjudicator", adjudicator)) if value is not _UNSET}
        return self._series_prepared(series_ap, self._cast_fields(cast), now=now, expected_version=expected_version)

    def update_series(self, series_ap, *, state=_UNSET, stop_reason=_UNSET, head_sha=_UNSET,
                      credited_head_sha=_UNSET, ruling_ap=_UNSET, clean=_UNSET, series_result=_UNSET,
                      evidence_home_ap=_UNSET, report_ap=_UNSET, report_error=_UNSET, report_key=_UNSET,
                      report_artifact_path=_UNSET, report_artifact_sha256=_UNSET, report_detail_ap=_UNSET,
                      series_git_diff_stat=_UNSET, series_git_files=_UNSET, now=None, expected_version=None) -> dict:
        values = self._arguments(locals(), json_fields=("series_git_files",))
        return self._mutate("relay_series", series_ap, values, now=now, expected_version=expected_version)

    def begin_close(self, series_ap, *, code, reason, detail="", now=None, expected_version=None) -> dict:
        if isinstance(code, bool) or code not in OUTCOME_CODES:
            raise RelayInvalidRecord("closing code must be 0, 1 or 3")
        return self._mutate("relay_series", series_ap, {
            "closing_code": code, "closing_reason": _text(reason, "reason"), "closing_detail": detail},
            now=now, expected_version=expected_version)

    def set_prescreen_pending(self, series_ap, *, run_id, at=None, expected_version=None) -> dict:
        stamp = self.clock() if at is None else _epoch(at, "at")
        return self._mutate("relay_series", series_ap, {
            "prescreen_pending_run_id": _text(run_id, "run_id"), "prescreen_pending_at": stamp},
            now=stamp, expected_version=expected_version)

    def record_prescreen(self, series_ap, *, prescreen_ap, open_handle=_UNSET, base_sha=None, head_sha=None,
                         artifact_path=None, artifact_sha256=None, summary=None, clean=None,
                         now=None, expected_version=None) -> dict:
        return self._mutate("relay_series", series_ap, {
            "prescreen_ap": prescreen_ap, "prescreen_open_handle": open_handle, "prescreen_base_sha": base_sha,
            "prescreen_head_sha": head_sha, "prescreen_artifact_path": artifact_path,
            "prescreen_artifact_sha256": artifact_sha256, "prescreen_summary_json": summary,
            "prescreen_pending_run_id": None, "prescreen_pending_at": None,
            "clean": clean if clean is not None else _UNSET}, now=now, expected_version=expected_version)

    def update_series_audit(self, series_ap, *, audit_status=_UNSET, audit_confidence=_UNSET,
                            audit_verdict_socket_ap=_UNSET, audit_work_order_count=_UNSET,
                            audit_finder_slot_after=_UNSET, audit_finder_slot_done=_UNSET,
                            audit_adjudicator_slot_after=_UNSET, audit_adjudicator_slot_done=_UNSET,
                            audit_slots_filled=_UNSET, audit_partial_role=_UNSET, audit_complete=_UNSET,
                            audit_deferred_flag=_UNSET, audit_deferred_report_ap=_UNSET,
                            audit_superseded_by_ap=_UNSET, audit_covered_by_series_ap=_UNSET,
                            audit_covered_by_report_ap=_UNSET, now=None, expected_version=None) -> dict:
        return self._mutate("relay_series", series_ap, self._arguments(locals()),
                            now=now, expected_version=expected_version)

    def record_acceptance(self, series_ap, *, kind, paths, before=None, after=None, head_sha=None,
                          ruling_ap=None, after_leg_num=None, after_evaluation_num=None,
                          baseline_status="available", baseline_detail="", recorded_at=None,
                          expected_version=None) -> dict:
        series = canon_ap(series_ap)
        stamp = self.clock() if recorded_at is None else _epoch(recorded_at, "recorded_at")
        recording = self._acceptance_row({
            "kind": kind, "paths": paths, "before": before, "after": after, "head_sha": head_sha,
            "ruling_ap": ruling_ap, "after_leg_num": after_leg_num, "after_evaluation_num": after_evaluation_num}, stamp)
        baseline = _fields("relay_series", {"acceptance_baseline_status": baseline_status,
                                            "acceptance_baseline_detail": baseline_detail,
                                            "acceptance_baseline_json": json.loads(recording["after_json"])})
        with self.store.write("relay") as tx:
            self._check_version(self._tx_series_row(tx, series), expected_version, "series")
            seq = self._append_recording(tx, series, recording)
            self._change(tx, "relay_series", series, {}, {**baseline, "updated_at": stamp}, stamp)
            return self._tx_domain_row(tx, "relay_acceptance_recordings", series, {"seq": seq})

    def append_series_order(self, series_ap, *, order_kind, piece_id=None, leg_num=None, ruling_ap=None,
                            check_ap=None, code=None, reason=None, status=None, flag_id=None,
                            landing_stop=None, data=None, step_up=None, detail="", recorded_at=None) -> dict:
        series = canon_ap(series_ap)
        stamp = self.clock() if recorded_at is None else _epoch(recorded_at, "recorded_at")
        order = self._order_row({
            "order_kind": order_kind, "piece_id": piece_id, "leg_num": leg_num, "ruling_ap": ruling_ap,
            "check_ap": check_ap, "code": code, "reason": reason, "status": status, "flag_id": flag_id,
            "landing_stop": landing_stop, "data": data, "step_up": step_up, "detail": detail}, stamp)
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            seq = self._append_order(tx, series, order)
            self._change(tx, "relay_series", series, {}, {"updated_at": stamp}, stamp)
            return self._tx_domain_row(tx, "relay_series_orders", series, {"seq": seq})

    def replace_leg_flags(self, series_ap, leg_num, flags, *, now=None) -> list[dict]:
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        orders = [self._order_row({**flag, "order_kind": "flag", "leg_num": leg_num}, stamp) for flag in flags]
        with self.store.write("relay") as tx:
            self._tx_leg_row(tx, series, leg_num)
            self._replace_flags(tx, series, leg_num, orders)
            self._change(tx, "relay_series", series, {}, {"updated_at": stamp}, stamp)
            rows = tx.execute(
                "SELECT * FROM relay_series_orders WHERE series_ap = ? AND order_kind = 'flag' AND leg_num = ? "
                "ORDER BY seq",
                (series, leg_num),
            ).fetchall()
            return [_decoded(dict(row)) for row in rows]

    # ------------------------------------------------------------------ pieces

    def update_piece(self, series_ap: str, piece_id: str, *, state: str | None = None, spills: int | None = None,
                     step_up_pending: bool | None = None, step_up_reason: str | None = None,
                     reopen_count: int | None = None, now: float | None = None,
                     expected_version: int | None = None) -> dict:
        """One piece's state, its spill count, and its step-up flag, compare-and-set on the piece's version."""
        series = canon_ap(series_ap)
        piece = _text(piece_id, "piece_id")
        new_state = None if state is None else _enum(state, "state", PIECE_STATES)
        if spills is not None and (isinstance(spills, bool) or not isinstance(spills, int) or spills < 0):
            raise RelayInvalidRecord(f"spills is a whole number >= 0, not {spills!r}")
        if reopen_count is not None and (isinstance(reopen_count, bool) or not isinstance(reopen_count, int)
                                         or reopen_count < 0):
            raise RelayInvalidRecord(f"reopen_count is a whole number >= 0, not {reopen_count!r}")
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            current = self._tx_domain_row(tx, "relay_pieces", series, {"piece_id": piece})
            self._check_version(current, expected_version, f"piece {piece} of series {series}")
            tx.execute(
                "UPDATE relay_pieces SET state = COALESCE(?, state), spills = COALESCE(?, spills), "
                "step_up_pending = COALESCE(?, step_up_pending), step_up_reason = COALESCE(?, step_up_reason), "
                "reopen_count = COALESCE(?, reopen_count), version = version + 1 "
                "WHERE series_ap = ? AND piece_id = ?",
                (new_state, spills, None if step_up_pending is None else _flag(step_up_pending), step_up_reason,
                 reopen_count, series, piece))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_domain_row(tx, "relay_pieces", series, {"piece_id": piece})

    # ------------------------------------------------------------------ legs and hand-ups

    def open_leg(self, series_ap: str, *, leg_num: int, phase: str = "build", role: str, socket_ap: str,
                 session_id: str | None = None, own_sessions: Sequence[str] = (), agent: str = "",
                 assigned_pieces: Sequence[str] = (), status: str = "running", base_sha: str = "",
                 head_sha: str | None = None, started_at: float | None = None,
                 header=None, agent_list: Sequence[str] = (), attempt_num: int = 1,
                 m1_message_id: int | None = None, back_message_id: int | None = None) -> dict:
        """One leg, with every session it opened recorded in its own value-set column."""
        series = canon_ap(series_ap)
        if isinstance(leg_num, bool) or not isinstance(leg_num, int) or leg_num < 1:
            raise RelayInvalidRecord(f"leg_num is a whole number >= 1, not {leg_num!r}")
        phase = _enum(phase, "phase", LEG_PHASES)
        normalized_role = normalize_role(role)
        socket = _handle(socket_ap)
        if session_id is not None:
            session_id = _text(session_id, "session_id")
        sessions = _session_set(session_id, own_sessions)
        who = "" if agent == "" and status == "prepared" else _text(agent, "agent")
        pieces = _strings(assigned_pieces, "assigned_pieces")
        status = _enum(status, "status", LEG_STATUSES)
        base = base_sha if base_sha == "" else _text(base_sha, "base_sha")
        head = None if head_sha is None else _text(head_sha, "head_sha")
        start = self.clock() if started_at is None else _epoch(started_at, "started_at")
        attempt = _integer(attempt_num, "attempt_num", 1)
        m1_id = None if m1_message_id is None else _integer(m1_message_id, "m1_message_id", 1)
        back_id = None if back_message_id is None else _integer(back_message_id, "back_message_id", 1)
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            if tx.execute(
                "SELECT 1 FROM relay_legs WHERE series_ap = ? AND leg_num = ?", (series, leg_num)
            ).fetchone():
                raise RelayConflict(f"leg {leg_num} of series {series} already exists")
            tx.execute(
                "INSERT INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, session_id, own_sessions_json, "
                "agent, assigned_pieces_json, status, base_sha, head_sha, started_at, header_json, agent_list_json, "
                "attempt_num, m1_message_id, back_message_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (series, leg_num, phase, normalized_role, socket, session_id, _dump(sessions), who,
                 _dump(pieces), status, base, head, start, _dump(header) if header is not None else None,
                 _dump(_strings(agent_list, "agent_list")), attempt, m1_id, back_id))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (start, series))
            return self._tx_leg_row(tx, series, leg_num)

    def update_leg(self, series_ap: str, leg_num: int, *, status: str | None = None, session_id: str | None = None,
                   own_sessions: Sequence[str] | None = None, head_sha: str | None = None,
                   ended_at: float | None = None, expected_version: int | None = None,
                   phase=_UNSET, role=_UNSET, agent=_UNSET, assigned_pieces=_UNSET, header=_UNSET,
                   agent_list=_UNSET, agent_index=_UNSET, start_error=_UNSET,
                   attempt_num=_UNSET, m1_message_id=_UNSET, back_message_id=_UNSET,
                   back_check=_UNSET, back_reason=_UNSET, back_message=_UNSET, back_phase=_UNSET, back_scope=_UNSET,
                   back_counts=_UNSET, credited=_UNSET, landing_override=_UNSET, landing_stop=_UNSET,
                   has_series_result=_UNSET, series_result=_UNSET, destructive_ruling=_UNSET,
                   resumed_after=_UNSET, raw_addendum=_UNSET, checks=_UNSET, observation_flags=_UNSET,
                   switches=_UNSET, git_diff_stat=_UNSET, git_files=_UNSET, git_acceptance=_UNSET,
                   facts_refreshed_at=_UNSET, facts_sessions=_UNSET, facts_calls=_UNSET, facts_tokens=_UNSET,
                   facts_tests=_UNSET, facts_last_errors=_UNSET, started_at=_UNSET, now=None) -> dict:
        """CAS runtime and recovery fields; None on core 4 args stays no-op and _UNSET fields support explicit NULL."""
        values = self._arguments(locals(), json_fields=(
            "assigned_pieces", "header", "agent_list", "back_scope",
            "back_counts", "resumed_after", "checks", "observation_flags", "switches", "git_files", "git_acceptance",
            "facts_sessions", "facts_tokens", "facts_tests", "facts_last_errors"),
            exclude=("own_sessions", "destructive_ruling"))
        for key in ("status", "session_id", "head_sha", "ended_at"):
            if values.get(key) is None:
                values.pop(key, None)
        values.update(self._destructive_fields(destructive_ruling))
        values = _fields("relay_legs", values)
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            row = self._tx_leg_row(tx, series, leg_num)
            self._check_version(row, expected_version, "leg")
            sessions = json.loads(row["own_sessions_json"])
            sessions = _session_set(None, sessions + (
                [] if own_sessions is _UNSET or own_sessions is None else _strings(own_sessions, "own_sessions")))
            if session_id is not _UNSET and session_id is not None:
                sessions = _session_set(_text(session_id, "session_id"), sessions)
            values["own_sessions_json"] = _dump(sessions)
            self._change(tx, "relay_legs", series, {"leg_num": leg_num}, values, stamp)
            return self._tx_leg_row(tx, series, leg_num)

    # @beacon[
    #   id=engine-relay@RelayStore.record_handup,
    #   slice_labels=opc-relay-series,opc-engine,
    #   kind=ast,
    #   comment=Commits each authored landing into relay_leg_handups and relay_leg_refs inside one write tx with zero out-of-tx reads; only credited submissions advance the credited head.,
    # ]
    def record_handup(self, series_ap: str, leg_num: int, *, attempt: int | None = None, landing: str,
                      confidence: str, flag: str = "none", head_sha: str | None = None, base_sha: str | None = None,
                      leg_status: str = "credited", pieces_done: Sequence[str] = (), piece_open: str | None = None,
                      next_step: str | None = None, step_up: str | None = None, doubts: str = "",
                      flag_detail: str = "", evidence_path: str | None = None,
                      evidence_sha256: str | None = None, refs: Sequence[Mapping[str, Any]] = (),
                      recorded_at: float | None = None) -> dict:
        """Atomically retain the full authored hand-up and refs; only credited hand-ups advance credit."""
        series = canon_ap(series_ap)
        landing = _enum(landing, "landing", LANDINGS)
        confidence = normalize_confidence(confidence)
        flag = _enum(flag, "flag", FLAGS)
        status = _enum(leg_status, "leg_status", HANDUP_LEG_STATUSES)
        head = _text(head_sha, "head_sha", optional=True)
        base = _text(base_sha, "base_sha", optional=True)
        done = _strings(pieces_done, "pieces_done")
        step_up = None if step_up == "none" else _text(step_up, "step_up", optional=True)
        for name, text in (("doubts", doubts), ("flag_detail", flag_detail)):
            if not isinstance(text, str):
                raise RelayInvalidRecord(f"{name} must be text")
        if attempt is not None and (isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1):
            raise RelayInvalidRecord(f"attempt is a whole number >= 1, not {attempt!r}")
        refs_rows = [self._ref_row(index, ref) for index, ref in enumerate(refs, 1)]
        stamp = self.clock() if recorded_at is None else _epoch(recorded_at, "recorded_at")
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            self._tx_leg_row(tx, series, leg_num)
            if attempt is None:
                attempt = int(tx.execute(
                    "SELECT COALESCE(MAX(attempt), 0) + 1 FROM relay_leg_handups WHERE series_ap = ? AND leg_num = ?",
                    (series, leg_num)).fetchone()[0])
            tx.execute(
                "INSERT INTO relay_leg_handups(series_ap, leg_num, attempt, landing, confidence, flag, head_sha, "
                "base_sha, leg_status, pieces_done_json, piece_open, next_step, step_up, doubts, flag_detail, "
                "evidence_path, evidence_sha256, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (series, leg_num, attempt, landing, confidence, flag, head, base, status, _dump(done), piece_open,
                 next_step, step_up, doubts, flag_detail, evidence_path, evidence_sha256, stamp))
            for ref in refs_rows:
                tx.execute(
                    "INSERT INTO relay_leg_refs(series_ap, leg_num, attempt, seq, ref_kind, line_id, piece_id, detail) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (series, leg_num, attempt, ref["seq"], ref["ref_kind"], ref["line_id"], ref["piece_id"],
                     ref["detail"]))
            if head is not None:
                _update(tx, "relay_series", {"series_ap": series},
                        {"head_sha": head, "updated_at": stamp,
                         **({"credited_head_sha": head} if status == "credited" else {})}, version=True)
            tx.execute("UPDATE relay_legs SET head_sha = COALESCE(?, head_sha), version = version + 1 "
                       "WHERE series_ap = ? AND leg_num = ?",
                       (head, series, leg_num))
            return self._tx_domain_row(tx, "relay_leg_handups", series, {"leg_num": leg_num, "attempt": attempt})

    def record_leg_attempt(self, series_ap, leg_num, *, attempt_num=None, agent, session_id=None, status,
                           exit_code=None, detail=None, started_at=None, ended_at=None) -> dict:
        """Record a live start attempt and merge its session atomically."""
        series = canon_ap(series_ap)
        fields = {
            "agent": _text(agent, "agent"), "session_id": _text(session_id, "session_id", optional=True),
            "status": _enum(status, "attempt status",
                            ("starting", "running", "start_refused", "provider_error", "failed", "landed")),
            "exit_code": exit_code, "detail": detail, "started_at": _epoch(started_at, "started_at"),
            "ended_at": _epoch(ended_at, "ended_at", optional=True)}
        if exit_code is not None and (isinstance(exit_code, bool) or not isinstance(exit_code, int)):
            raise RelayInvalidRecord("attempt exit_code must be an integer or null")
        if attempt_num is not None:
            _integer(attempt_num, "attempt_num", 1)
        with self.store.write("relay") as tx:
            leg = self._tx_leg_row(tx, series, leg_num)
            if attempt_num is None:
                attempt_num = self._tx_next_seq(tx, "relay_leg_attempts", series, "attempt_num", {"leg_num": leg_num})
            _insert(tx, "relay_leg_attempts", {"series_ap": series, "leg_num": leg_num,
                                               "attempt_num": attempt_num, **fields},
                    keys=("series_ap", "leg_num", "attempt_num"))
            sessions = _session_set(session_id, json.loads(leg["own_sessions_json"]))
            self._change(tx, "relay_legs", series, {"leg_num": leg_num}, {"own_sessions_json": _dump(sessions)},
                         self.clock())
            return self._tx_domain_row(tx, "relay_leg_attempts", series,
                                       {"leg_num": leg_num, "attempt_num": attempt_num})

    def upsert_evaluation(self, series_ap, leg_num, evaluation_num, *, status=_UNSET, running_command=_UNSET,
                          checks=_UNSET, ledger_status=_UNSET, ledger_detail=_UNSET, ledger_path=_UNSET,
                          ledger_sha256=_UNSET, git_status=_UNSET, git_detail=_UNSET, git_base_sha=_UNSET,
                          git_head_sha=_UNSET, git_summary=_UNSET, git_integrity=_UNSET, receipts_status=_UNSET,
                          receipts_detail=_UNSET, facts_refreshed_at=_UNSET, facts_sessions=_UNSET,
                          facts_calls=_UNSET, facts_tokens=_UNSET, facts_tests=_UNSET, facts_last_errors=_UNSET,
                          facts_claims=_UNSET, facts_done_when_items=_UNSET, result_action=_UNSET,
                          result_reason=_UNSET, result_detail=_UNSET, result_complete=_UNSET,
                          result_causes=_UNSET, result_flags=_UNSET, addendum=_UNSET, raw_addendum=_UNSET,
                          pub_key=_UNSET, evidence_handle=_UNSET, evidence_file=_UNSET, evidence_json_path=_UNSET,
                          evidence_bytes=_UNSET, evidence_sha256=_UNSET, summary_written=_UNSET, credited=_UNSET,
                          abandoned=_UNSET, now=None) -> dict:
        values = _fields("relay_evaluations", self._arguments(locals(), json_fields=(
            "checks", "git_summary", "git_integrity", "facts_sessions", "facts_tokens", "facts_tests",
            "facts_last_errors", "facts_claims", "facts_done_when_items", "result_causes", "result_flags",
            "addendum", "evidence_json_path")))
        series = canon_ap(series_ap)
        _integer(evaluation_num, "evaluation_num", 1)
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            self._tx_leg_row(tx, series, leg_num)
            exists = tx.execute(
                "SELECT created_at FROM relay_evaluations WHERE series_ap = ? AND leg_num = ? AND evaluation_num = ?",
                (series, leg_num, evaluation_num),
            ).fetchone()
            _insert(tx, "relay_evaluations", {
                "series_ap": series, "leg_num": leg_num, "evaluation_num": evaluation_num,
                "created_at": exists["created_at"] if exists else stamp, "updated_at": stamp, **values},
                keys=("series_ap", "leg_num", "evaluation_num"))
            self._change(tx, "relay_legs", series, {"leg_num": leg_num}, {}, stamp, version=False)
            return self._tx_domain_row(tx, "relay_evaluations", series,
                                       {"leg_num": leg_num, "evaluation_num": evaluation_num})

    # ------------------------------------------------------------------ delegated piece checks

    def set_piece_check_phase(self, series_ap, *, active=True, leg_num=None, evaluation_num=None, queue=(),
                              reasons=None, current_check_id=None, resolved=(), cause_detail=None,
                              stop_reason=None, stop_detail=None, stop_landing_stop=None, stop_note=None,
                              transitioned=False, note=None, now=None, expected_version=None) -> dict:
        values = _fields("relay_piece_check_phases", {
            "active": active, "leg_num": leg_num, "evaluation_num": evaluation_num, "queue_json": list(queue),
            "reasons_json": reasons or {}, "current_check_id": current_check_id, "resolved_json": list(resolved),
            "cause_detail": cause_detail, "stop_reason": stop_reason, "stop_detail": stop_detail,
            "stop_landing_stop": stop_landing_stop, "stop_note": stop_note, "transitioned": transitioned, "note": note})
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            existing = tx.execute(
                "SELECT * FROM relay_piece_check_phases WHERE series_ap = ?", (series,)
            ).fetchone()
            current = _decoded(dict(existing)) if existing is not None else None
            self._check_version(current or {"version": 0}, expected_version, "piece check phase")
            if current is None:
                _insert(tx, "relay_piece_check_phases", {"series_ap": series, "updated_at": stamp, **values})
            else:
                _update(tx, "relay_piece_check_phases", {"series_ap": series},
                        {"updated_at": stamp, **values}, version=True)
            self._change(tx, "relay_piece_check_phases", series, {}, {}, stamp, version=False)
            return self._tx_domain_row(tx, "relay_piece_check_phases", series)

    def update_piece_check_phase(self, series_ap, *, active=_UNSET, leg_num=_UNSET, evaluation_num=_UNSET,
                                 queue=_UNSET, reasons=_UNSET, current_check_id=_UNSET, resolved=_UNSET,
                                 cause_detail=_UNSET, stop_reason=_UNSET, stop_detail=_UNSET,
                                 stop_landing_stop=_UNSET, stop_note=_UNSET, transitioned=_UNSET, note=_UNSET,
                                 now=None, expected_version=None) -> dict:
        values = self._arguments(locals(), json_fields=("queue", "reasons", "resolved"))
        values.update(leg_num=leg_num, evaluation_num=evaluation_num,
                      updated_at=self.clock() if now is None else _epoch(now, "now"))
        return self._mutate("relay_piece_check_phases", series_ap, values, now=now,
                            expected_version=expected_version)

    def open_piece_check(self, series_ap: str, *, check_id: str, piece_id: str, leg_num: int, phase: str = "open",
                         socket_ap: str | None = None, session_id: str | None = None, agent: str | None = None,
                         note: str | None = None, opened_at: float | None = None, check_num: int = 1,
                         evaluation_num=None, kind="build", reason=None, pins=None, attempt_num: int = 1,
                         m1_message_id: int | None = None, back_message_id: int | None = None) -> dict:
        """One delegated piece check, opened by its implementation leg."""
        series = canon_ap(series_ap)
        check = _text(check_id, "check_id")
        piece = _text(piece_id, "piece_id")
        if isinstance(leg_num, bool) or not isinstance(leg_num, int) or leg_num < 1:
            raise RelayInvalidRecord(f"leg_num is a whole number >= 1, not {leg_num!r}")
        phase = _enum(phase, "phase", CHECK_PHASES)
        socket = _handle(socket_ap) if socket_ap is not None else None
        start = self.clock() if opened_at is None else _epoch(opened_at, "opened_at")
        extra = _fields("relay_piece_checks", {
            "check_num": check_num, "evaluation_num": evaluation_num,
            "kind": kind, "reason": reason, "attempt_num": attempt_num,
            "m1_message_id": m1_message_id, "back_message_id": back_message_id,
        })
        if pins is not None:
            if not isinstance(pins, Mapping):
                raise RelayInvalidRecord("piece check pins must be an object")
            extra.update(pin_from_sha=pins.get("from_sha", pins.get("from")),
                         pin_to_sha=pins.get("to_sha", pins.get("to")),
                         pin_prompt_sha256=pins.get("prompt_sha256", pins.get("prompt")))
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            if tx.execute(
                "SELECT 1 FROM relay_piece_checks WHERE series_ap = ? AND check_id = ?",
                (series, check),
            ).fetchone():
                raise RelayConflict(f"piece check {check} of series {series} already exists")
            _insert(tx, "relay_piece_checks", {"series_ap": series, "check_id": check, "piece_id": piece,
                                               "leg_num": leg_num, "phase": phase, "socket_ap": socket,
                                               "session_id": session_id, "agent": agent, "note": note,
                                               "opened_at": start, **extra})
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (start, series))
            return self._tx_piece_check_row(tx, series, check)

    def submit_piece_check(self, series_ap: str, check_id: str, *, verdict: str, phase: str = "applied",
                           note: str | None = None, applied_at: float | None = None,
                           expected_version: int | None = None, verdict_reason=_UNSET, verdict_line=_UNSET,
                           findings_text=_UNSET, socket_ap=_UNSET, session_id=_UNSET, agent=_UNSET) -> dict:
        """One check's typed verdict and its applied phase, compare-and-set on the check's version."""
        series = canon_ap(series_ap)
        check = _text(check_id, "check_id")
        if isinstance(verdict, Mapping):
            if verdict_reason is _UNSET:
                verdict_reason = verdict.get("reason")
            verdict = verdict.get("verdict")
        verdict = _enum(verdict, "verdict", CHECK_VERDICTS)
        phase = _enum(phase, "phase", CHECK_PHASES)
        stamp = self.clock() if applied_at is None else _epoch(applied_at, "applied_at")
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            row = self._tx_piece_check_row(tx, series, check)
            self._check_version(row, expected_version, f"piece check {check} of series {series}")
            tx.execute(
                "UPDATE relay_piece_checks SET verdict = ?, phase = ?, note = COALESCE(?, note), applied_at = ?, "
                "version = version + 1 WHERE series_ap = ? AND check_id = ?",
                (verdict, phase, note, stamp, series, check))
            _update(tx, "relay_piece_checks", {"series_ap": series, "check_id": check}, _fields(
                "relay_piece_checks", {"verdict_reason": verdict_reason, "verdict_line": verdict_line,
                                       "findings_text": findings_text, "socket_ap": socket_ap,
                                       "session_id": session_id, "agent": agent}))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_piece_check_row(tx, series, check)

    def update_piece_check(self, series_ap, check_id, *, phase=_UNSET, socket_ap=_UNSET, session_id=_UNSET,
                           agent=_UNSET, agent_index=_UNSET, restarted=_UNSET, followup_sent=_UNSET,
                           attempt_num=_UNSET, m1_message_id=_UNSET, back_message_id=_UNSET,
                           landed_session_id=_UNSET, landed_at=_UNSET, verdict=_UNSET, verdict_reason=_UNSET,
                           verdict_line=_UNSET, findings_text=_UNSET, application_ap=_UNSET, action=_UNSET,
                           problem=_UNSET, not_applied_reason=_UNSET, observed_at=_UNSET,
                           observation_value=_UNSET, observation_published=_UNSET, observation_error=_UNSET,
                           attempts=_UNSET, note=_UNSET, applied_at=_UNSET, now=None, expected_version=None) -> dict:
        values = self._arguments(locals(), json_fields=("observation_value", "attempts"))
        if isinstance(verdict, Mapping):
            values["verdict"] = verdict.get("verdict")
            if verdict_reason is _UNSET:
                values["verdict_reason"] = verdict.get("reason")
        return self._mutate("relay_piece_checks", series_ap, values, keys={"check_id": _text(check_id, "check_id")},
                            now=now, expected_version=expected_version)

    # ------------------------------------------------------------------ audits

    def open_audit(self, series_ap: str, *, audit_id: str, role: str, socket_ap: str,
                   session_id: str | None = None, prescreen_run_id: str | None = None,
                   finder_state: str | None = None, started_at: float | None = None,
                   attempt_num: int = 1, m1_message_id: int | None = None,
                   back_message_id: int | None = None) -> dict:
        """One audit seat (the finder or the adjudicator), opened with its socket and its optional state."""
        series = canon_ap(series_ap)
        audit = _text(audit_id, "audit_id")
        role = _enum(role, "role", AUDIT_ROLES)
        socket = _handle(socket_ap)
        state = None if finder_state is None else _enum(finder_state, "finder_state", FINDER_STATES)
        start = self.clock() if started_at is None else _epoch(started_at, "started_at")
        attempt = _integer(attempt_num, "attempt_num", 1)
        m1_id = None if m1_message_id is None else _integer(m1_message_id, "m1_message_id", 1)
        back_id = None if back_message_id is None else _integer(back_message_id, "back_message_id", 1)
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            if tx.execute(
                "SELECT 1 FROM relay_audits WHERE series_ap = ? AND audit_id = ?", (series, audit)
            ).fetchone():
                raise RelayConflict(f"audit {audit} of series {series} already exists")
            tx.execute(
                "INSERT INTO relay_audits(series_ap, audit_id, role, socket_ap, session_id, prescreen_run_id, "
                "finder_state, started_at, attempt_num, m1_message_id, back_message_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (series, audit, role, socket, session_id, prescreen_run_id, state, start, attempt, m1_id, back_id))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (start, series))
            return self._tx_audit_row(tx, series, audit)

    def update_audit_slot(self, series_ap, audit_id, *, slot_phase=_UNSET, slot_filled=_UNSET,
                          session_id=_UNSET, agent=_UNSET, attempt_num=_UNSET, m1_message_id=_UNSET,
                          back_message_id=_UNSET, detail=_UNSET, finished_at=_UNSET, expected_version=None) -> dict:
        return self._mutate("relay_audits", series_ap, self._arguments(locals()),
                            keys={"audit_id": _text(audit_id, "audit_id")}, expected_version=expected_version)

    def complete_finder(self, series_ap: str, audit_id: str, *, finder_state: str = "complete",
                        finished_at: float | None = None, expected_version: int | None = None) -> dict:
        """The finder's own state change (complete, partial or failed), compare-and-set on the audit's version."""
        series = canon_ap(series_ap)
        audit = _text(audit_id, "audit_id")
        state = _enum(finder_state, "finder_state", FINDER_STATES)
        stamp = self.clock() if finished_at is None else _epoch(finished_at, "finished_at")
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            row = self._tx_audit_row(tx, series, audit)
            self._check_version(row, expected_version, f"audit {audit} of series {series}")
            tx.execute(
                "UPDATE relay_audits SET finder_state = ?, finished_at = ?, version = version + 1 "
                "WHERE series_ap = ? AND audit_id = ?", (state, stamp, series, audit))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_audit_row(tx, series, audit)

    def record_audit_verdict(self, series_ap: str, audit_id: str, *, verdict: str, confidence: str,
                             verdict_ap: str | None = None, work_order_items: Sequence[Mapping[str, Any]] = (),
                             finished_at: float | None = None, expected_version: int | None = None) -> dict:
        """The adjudicator's verdict, its confidence and the Work Order it raised, in ONE transaction."""
        series = canon_ap(series_ap)
        audit = _text(audit_id, "audit_id")
        verdict = normalize_verdict(verdict)
        confidence = normalize_confidence(confidence)
        verdict_handle = canon_ap(verdict_ap) if verdict_ap is not None else None
        items = [self._work_order_row(index, item) for index, item in enumerate(work_order_items, 1)]
        stamp = self.clock() if finished_at is None else _epoch(finished_at, "finished_at")
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            row = self._tx_audit_row(tx, series, audit)
            self._check_version(row, expected_version, f"audit {audit} of series {series}")
            tx.execute(
                "UPDATE relay_audits SET verdict = ?, confidence = ?, verdict_ap = ?, finished_at = ?, "
                "version = version + 1 WHERE series_ap = ? AND audit_id = ?",
                (verdict, confidence, verdict_handle, stamp, series, audit))
            tx.execute("DELETE FROM relay_work_order_items WHERE series_ap = ? AND audit_id = ?", (series, audit))
            for item in items:
                tx.execute(
                    "INSERT INTO relay_work_order_items(series_ap, audit_id, item_id, piece_id, severity, status, "
                    "summary) VALUES (?,?,?,?,?,?,?)",
                    (series, audit, item["item_id"], item["piece_id"], item["severity"], item["status"],
                     item["summary"]))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            return self._tx_audit_row(tx, series, audit)

    # ------------------------------------------------------------------ atomic cross-table transitions

    # @beacon[
    #   id=engine-relay@RelayStore.credit_landing,
    #   slice_labels=opc-relay-series,opc-engine,
    #   kind=ast,
    #   comment=Atomically credit an evaluation and leg, update piece state and leg flags, append acceptance hashes and advance evaluated versus credited heads under series CAS with zero out-of-tx reads or tx.event.,
    # ]
    def credit_landing(self, series_ap, leg_num, evaluation_num, *, head_sha=None, credited_head_sha=None,
                       leg_status=None, raw_addendum=_UNSET, checks=_UNSET, has_series_result=_UNSET,
                       series_result=_UNSET, pieces_done=(), piece_updates=(), leg_flags=(),
                       acceptance_recording=None, now=None, expected_version=None) -> dict:
        """Credit an evaluation, its leg, piece changes, flags and optional acceptance hashes in one CAS tx."""
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        root_values = _fields("relay_series", {
            "head_sha": head_sha if head_sha is not None else _UNSET,
            "credited_head_sha": credited_head_sha if credited_head_sha is not None else (
                head_sha if head_sha is not None else _UNSET)})
        leg_values = _fields("relay_legs", {
            "status": leg_status if leg_status is not None else "processed", "credited": True,
            "head_sha": head_sha if head_sha is not None else _UNSET,
            "raw_addendum": raw_addendum, "checks_json": checks, "has_series_result": has_series_result,
            "series_result": series_result})
        changes = [(piece, {"state": "done", "step_up_pending": 0, "step_up_reason": None})
                   for piece in _strings(pieces_done, "pieces_done")]
        if isinstance(piece_updates, Mapping):
            piece_updates = [{"piece_id": key, **value} for key, value in piece_updates.items()]
        for item in piece_updates:
            if not isinstance(item, Mapping):
                raise RelayInvalidRecord("piece updates must be objects")
            piece = _text(item.get("piece_id", item.get("piece")), "piece_id")
            allowed = {"state", "spills", "step_up_pending", "step_up_reason", "reopen_count",
                       "reopened_ruling_ap", "reopened_check_ap"}
            if set(item) - allowed - {"piece", "piece_id"}:
                raise RelayInvalidRecord("piece update contains unknown fields")
            values = {key: value for key, value in item.items() if key in allowed}
            if "state" in values:
                values["state"] = _enum(values["state"], "piece state", PIECE_STATES)
            changes.append((piece, _fields("relay_pieces", values)))
        orders = [self._order_row({**flag, "order_kind": "flag", "leg_num": leg_num}, stamp) for flag in leg_flags]
        acceptance = self._acceptance_row(acceptance_recording, stamp) if acceptance_recording is not None else None
        with self.store.write("relay") as tx:
            root = self._tx_series_row(tx, series)
            self._check_version(root, expected_version, "series")
            self._tx_leg_row(tx, series, leg_num)
            self._tx_domain_row(tx, "relay_evaluations", series, {"leg_num": leg_num, "evaluation_num": evaluation_num})
            for piece, values in changes:
                self._tx_domain_row(tx, "relay_pieces", series, {"piece_id": piece})
                _update(tx, "relay_pieces", {"series_ap": series, "piece_id": piece}, values, version=True)
            _update(tx, "relay_evaluations", {"series_ap": series, "leg_num": leg_num,
                                              "evaluation_num": evaluation_num},
                    {"credited": 1, "status": "completed", "updated_at": stamp})
            _update(tx, "relay_legs", {"series_ap": series, "leg_num": leg_num}, leg_values, version=True)
            self._replace_flags(tx, series, leg_num, orders)
            if acceptance is not None:
                self._append_recording(tx, series, acceptance)
            self._change(tx, "relay_series", series, {}, {**root_values, "updated_at": stamp}, stamp)
            return self._tx_series_row(tx, series)

    # @beacon[
    #   id=engine-relay@RelayStore.apply_resume,
    #   slice_labels=opc-relay-series,opc-engine,
    #   kind=ast,
    #   comment=Resume a format-3 series under one CAS with typed plan and cast refresh, leg re-entry and evaluation abandonment, explicit reopen-marker clearing, retired piece history, ruled orders, unstarted-leg archival and delegated phase completion (refusing legacy format-1/2 series with legacy_format).,
    # ]
    def apply_resume(self, series_ap, *, expected_version, state="running",
                     standing_prompt_sha256=_UNSET, ruling_ap=_UNSET, head_sha=_UNSET, cast_updates=None,
                     plan_series=None, standing_lines=None, pieces=None, reopen_orders=(), hand_up_orders=(),
                     acceptance_recording=None, archive_unstarted_leg_num=None, clear_audit_partial=False,
                     reopen_audit_partial_role=None, audit_deferred=False, deferred_report_ap=None,
                     finish_piece_check_phase=False, phase_outcome=None, leg_reentries=(), cleared_reopens=(),
                     clear_piece_check_phase=False, now=None) -> dict:
        """Atomically resume the plan, legs, evaluations and reopen markers under series CAS (format 3 only)."""
        series = canon_ap(series_ap)
        _integer(expected_version, "expected_version", 1)
        stamp = self.clock() if now is None else _epoch(now, "now")
        values = _fields("relay_series", {
            "state": state, "standing_prompt_sha256": standing_prompt_sha256, "ruling_ap": ruling_ap,
            "head_sha": head_sha,
            "outcome_code": None, "outcome_reason": None, "outcome_detail": None, "outcome_landing_stop": None,
            "report_ap": None, "report_error": None, "stop_reason": None, "cancel_requested": 0,
            "step_up_unavailable_detail": None, "step_up_unavailable_agents_json": None,
            "closing_code": None, "closing_reason": None, "closing_detail": None, "updated_at": stamp})
        values.update(self._cast_fields(cast_updates))
        values.update(self._plan_fields(plan_series))
        lines = None if standing_lines is None else [
            self._standing_line_row(index, line) for index, line in enumerate(standing_lines, 1)]
        plan = None if pieces is None else [self._piece_row(index, piece) for index, piece in enumerate(pieces, 1)]
        reopen = [self._order_row({**item, "order_kind": "reopen"}, stamp) for item in reopen_orders]
        hand_up = [self._order_row({**item, "order_kind": "hand_up"}, stamp) for item in hand_up_orders]
        acceptance = self._acceptance_row(acceptance_recording, stamp) if acceptance_recording is not None else None
        cleared = _strings(cleared_reopens, "cleared_reopens")
        reentries = []
        for item in leg_reentries:
            if not isinstance(item, Mapping) or set(item) - {
                "leg_num", "status", "agent_index", "resumed_after", "destructive_ruling",
                "abandoned_evaluation_num"
            }:
                raise RelayInvalidRecord("leg re-entry contains invalid fields")
            number = _integer(item.get("leg_num"), "leg_num", 1)
            leg_values = _fields("relay_legs", {
                "status": item.get("status", _UNSET), "agent_index": item.get("agent_index", _UNSET),
                "resumed_after_json": item.get("resumed_after", _UNSET),
                **self._destructive_fields(item.get("destructive_ruling", _UNSET))})
            abandoned = item.get("abandoned_evaluation_num")
            if abandoned is not None:
                abandoned = _integer(abandoned, "abandoned_evaluation_num", 1)
            reentries.append((number, leg_values, abandoned))
        if clear_audit_partial:
            values.update(audit_partial_role=None)
        if reopen_audit_partial_role is not None:
            values.update(audit_partial_role=_enum(reopen_audit_partial_role, "audit partial role", AUDIT_ROLES),
                          audit_complete=0)
        if audit_deferred:
            values.update(audit_status="deferred", audit_deferred_flag=1,
                          audit_deferred_report_ap=_handle(deferred_report_ap) if deferred_report_ap is not None else None)
        with self.store.write("relay") as tx:
            current = self._tx_series_row(tx, series)
            _require_format_3(current, series)
            self._check_version(current, expected_version, "series")
            if plan is not None:
                ids = {piece["piece_id"] for piece in plan}
                old = [
                    _decoded(dict(r)) for r in tx.execute(
                        "SELECT * FROM relay_pieces WHERE series_ap = ? ORDER BY ordinal, piece_id",
                        (series,),
                    ).fetchall()
                ]
                missing = [piece["piece_id"] for piece in old
                           if piece["state"] in ("done", "reopened") and piece["piece_id"] not in ids]
                if missing:
                    raise RelayInvalidRecord("revised plan omits done or reopened pieces: " + ", ".join(missing))
                for piece in plan:
                    columns = {"series_ap": series, **self._piece_columns(piece)}
                    names = tuple(columns)
                    refresh = [name for name in names if name not in ("series_ap", "piece_id", "state")]
                    tx.execute(
                        f"INSERT INTO relay_pieces({', '.join(names)}) VALUES ({', '.join('?' for _ in names)}) "
                        "ON CONFLICT(series_ap, piece_id) DO UPDATE SET "
                        + ", ".join(f"{name}=excluded.{name}" for name in refresh)
                        + ", state=CASE WHEN relay_pieces.state='retired' THEN 'open' ELSE relay_pieces.state END"
                        ", version=relay_pieces.version + 1", tuple(columns.values()))
                for piece in old:
                    if piece["piece_id"] not in ids and piece["state"] in ("open", "handed_up", "blocked"):
                        _update(tx, "relay_pieces", {"series_ap": series, "piece_id": piece["piece_id"]},
                                {"state": "retired", "step_up_pending": 0, "step_up_reason": None, "spills": 0},
                                version=True)
            if lines is not None:
                tx.execute("DELETE FROM relay_standing_lines WHERE series_ap = ?", (series,))
                for line in lines:
                    _insert(tx, "relay_standing_lines", {"series_ap": series, **line})
            for piece_id in cleared:
                self._tx_domain_row(tx, "relay_pieces", series, {"piece_id": piece_id})
                _update(tx, "relay_pieces", {"series_ap": series, "piece_id": piece_id},
                        {"reopened_ruling_ap": None, "reopened_check_ap": None}, version=True)
            for order in reopen:
                piece = self._tx_domain_row(tx, "relay_pieces", series, {"piece_id": order["piece_id"]})
                _update(tx, "relay_pieces", {"series_ap": series, "piece_id": order["piece_id"]},
                        {"state": "reopened", "reopen_count": piece["reopen_count"] + 1, "spills": 0,
                         "step_up_pending": 0, "step_up_reason": None, "reopened_ruling_ap": order.get("ruling_ap"),
                         "reopened_check_ap": order.get("check_ap")}, version=True)
                self._append_order(tx, series, order)
            for order in hand_up:
                self._tx_domain_row(tx, "relay_pieces", series, {"piece_id": order["piece_id"]})
                _update(tx, "relay_pieces", {"series_ap": series, "piece_id": order["piece_id"]},
                        {"state": "handed_up", "step_up_pending": 1, "step_up_reason": order.get("reason"),
                         "spills": 0}, version=True)
                self._append_order(tx, series, order)
            if acceptance is not None:
                self._append_recording(tx, series, acceptance)
            if archive_unstarted_leg_num is not None:
                self._archive_leg(tx, series, archive_unstarted_leg_num, "unstarted", stamp)
            for number, leg_values, abandoned in reentries:
                self._tx_leg_row(tx, series, number)
                if leg_values:
                    self._change(tx, "relay_legs", series, {"leg_num": number}, leg_values, stamp)
                if abandoned is not None:
                    keys = {"leg_num": number, "evaluation_num": abandoned}
                    self._tx_domain_row(tx, "relay_evaluations", series, keys)
                    self._change(tx, "relay_evaluations", series, keys,
                                 {"status": "abandoned", "abandoned": 1, "updated_at": stamp}, stamp,
                                 version=False)
            if finish_piece_check_phase:
                self._tx_domain_row(tx, "relay_piece_check_phases", series)
                phase = {"active": 0, "transitioned": 1, "updated_at": stamp}
                if phase_outcome is not None:
                    if not isinstance(phase_outcome, Mapping):
                        raise RelayInvalidRecord("phase_outcome must be an object")
                    phase.update(_fields("relay_piece_check_phases", {
                        "stop_reason": phase_outcome.get("reason"), "stop_detail": phase_outcome.get("detail"),
                        "stop_landing_stop": phase_outcome.get("landing_stop"), "stop_note": phase_outcome.get("note")}))
                _update(tx, "relay_piece_check_phases", {"series_ap": series}, phase, version=True)
            elif clear_piece_check_phase:
                self._tx_domain_row(tx, "relay_piece_check_phases", series)
                self._change(tx, "relay_piece_check_phases", series, {},
                             {"active": 0, "stop_reason": None, "stop_detail": None,
                              "stop_landing_stop": None, "stop_note": None, "updated_at": stamp}, stamp)
            self._change(tx, "relay_series", series, {}, values, stamp)
            return self._tx_series_row(tx, series)

    def defer_or_archive_leg(self, series_ap, leg_num, *, disposition="step_up_deferred",
                             step_up_unavailable=None, now=None, expected_version=None) -> dict:
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        values = {}
        if step_up_unavailable is not None:
            if not isinstance(step_up_unavailable, Mapping):
                raise RelayInvalidRecord("step_up_unavailable must contain detail and agents")
            values = _fields("relay_series", {
                "step_up_unavailable_detail": step_up_unavailable.get("detail"),
                "step_up_unavailable_agents_json": _strings(step_up_unavailable.get("agents"), "unavailable agents")})
        with self.store.write("relay") as tx:
            self._check_version(self._tx_series_row(tx, series), expected_version, "series")
            archive = self._archive_leg(tx, series, leg_num, disposition, stamp)
            self._change(tx, "relay_series", series, {}, {**values, "updated_at": stamp}, stamp)
            return archive

    # ------------------------------------------------------------------ test runs

    def record_test_run(self, series_ap: str, *, run_id: str, leg_num: int | None = None, scope_kind: str,
                        test_selector: str, exit_code: int, passed: int = 0, failed: int = 0, errors: int = 0,
                        duration_s: float = 0.0, artifact_path: str | None = None,
                        artifact_sha256: str | None = None, recorded_at: float | None = None) -> dict:
        """One recorded test run: its selector, its counts, and its artifact's hash."""
        series = canon_ap(series_ap)
        run = _text(run_id, "run_id")
        scope = _enum(scope_kind, "scope_kind", TEST_SCOPES)
        selector = _text(test_selector, "test_selector")
        if isinstance(exit_code, bool) or not isinstance(exit_code, int):
            raise RelayInvalidRecord(f"exit_code is a whole number, not {exit_code!r}")
        for name, value in (("passed", passed), ("failed", failed), ("errors", errors)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise RelayInvalidRecord(f"{name} is a whole number >= 0, not {value!r}")
        duration = _epoch(duration_s, "duration_s")
        if duration < 0:
            raise RelayInvalidRecord(f"duration_s is >= 0, not {duration!r}")
        if leg_num is not None and (isinstance(leg_num, bool) or not isinstance(leg_num, int) or leg_num < 1):
            raise RelayInvalidRecord(f"leg_num is a whole number >= 1, not {leg_num!r}")
        stamp = self.clock() if recorded_at is None else _epoch(recorded_at, "recorded_at")
        with self.store.write("relay") as tx:
            self._tx_series_row(tx, series)
            if tx.execute("SELECT 1 FROM relay_test_runs WHERE run_id = ?", (run,)).fetchone():
                raise RelayConflict(f"test run {run} is already recorded")
            tx.execute(
                "INSERT INTO relay_test_runs(run_id, series_ap, leg_num, scope_kind, test_selector, exit_code, "
                "passed, failed, errors, duration_s, artifact_path, artifact_sha256, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run, series, leg_num, scope, selector, int(exit_code), int(passed), int(failed), int(errors),
                 duration, artifact_path, artifact_sha256, stamp))
            row = tx.execute("SELECT * FROM relay_test_runs WHERE run_id = ?", (run,)).fetchone()
            return dict(row)

    # ------------------------------------------------------------------ pure one-way renderers

    @staticmethod
    def render_series_report_markdown(row: Mapping[str, Any], *, pieces: Sequence[Mapping[str, Any]] = (),
                                      legs: Sequence[Mapping[str, Any]] = (),
                                      audits: Sequence[Mapping[str, Any]] = ()) -> str:
        """One series as its report's Markdown, from rows alone: state, roots, outcome, and child tables."""
        data = dict(row)
        lines = [f"## Series {data.get('series_ap', '')}", "",
                 f"- **State:** {data.get('state', '')}",
                 f"- **Program:** {data.get('program_ap', '')}",
                 f"- **Branch:** {data.get('branch', '')}",
                 f"- **Base:** {data.get('base_sha', '')}",
                 f"- **Head:** {data.get('head_sha', '')}",
                 f"- **Worktree:** {data.get('worktree_path', '')}",
                 f"- **Scratch:** {data.get('scratch_path') or 'none'}"]
        if data.get("outcome_reason") is not None:
            lines.append(f"- **Outcome:** {data.get('outcome_code')} · {data.get('outcome_reason')}"
                         + (f" · {data.get('outcome_landing_stop')}" if data.get("outcome_landing_stop") else ""))
        elif data.get("stop_reason"):
            lines.append(f"- **Stopped:** {data.get('stop_reason')}")
        if data.get("report_ap"):
            lines.append(f"- **Report:** {data.get('report_ap')}")
        if pieces:
            lines += ["", "### Pieces", ""]
            for piece in pieces:
                lines.append(f"- **{piece.get('piece_id')}** · {piece.get('risk')}"
                             + (f" · {piece.get('route')}" if piece.get("route") else "")
                             + f" · {piece.get('state')}")
        if legs:
            lines += ["", "### Legs", ""]
            lines += [RelayStore.render_leg_markdown(leg).rstrip() for leg in legs]
        if audits:
            lines += ["", "### Audits", ""]
            for audit in audits:
                lines.append(f"- **{audit.get('audit_id')}** · {audit.get('role')}"
                             + (f" · {audit.get('finder_state')}" if audit.get("finder_state") else "")
                             + (f" · {audit.get('verdict')}" if audit.get("verdict") else ""))
        return "\n".join(lines) + "\n"

    @staticmethod
    def render_leg_markdown(row: Mapping[str, Any]) -> str:
        """One leg as one Markdown block, from its row alone."""
        data = dict(row)
        head = f"#### Leg {data.get('leg_num')} · {data.get('phase')} · {data.get('role')} · {data.get('status')}"
        lines = [head, "", f"- **Socket:** {data.get('socket_ap', '')}", f"- **Agent:** {data.get('agent', '')}"]
        if data.get("session_id"):
            lines.append(f"- **Session:** {data.get('session_id')}")
        if data.get("own_sessions_json"):
            try:
                sessions = json.loads(data["own_sessions_json"])
            except (TypeError, ValueError):
                sessions = []
            if sessions:
                lines.append(f"- **Sessions:** {', '.join(str(item) for item in sessions)}")
        lines.append(f"- **Base → head:** {data.get('base_sha', '')} → {data.get('head_sha') or 'unlanded'}")
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------------ internals (tx-only reads)

    def _series_prepared(self, series_ap, values, *, now=None, expected_version=None) -> dict:
        """Commit already encoded plan/cast fields without serializing their JSON a second time."""
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            self._check_version(self._tx_series_row(tx, series), expected_version, "series")
            self._change(tx, "relay_series", series, {}, {**values, "updated_at": stamp}, stamp)
            return self._tx_series_row(tx, series)

    def _tx_next_seq(self, tx, table, series, column="seq", keys=None) -> int:
        where = {"series_ap": series, **(keys or {})}
        row = tx.execute(
            f"SELECT COALESCE(MAX({column}), 0) + 1 FROM {table} WHERE "
            + " AND ".join(f"{key} = ?" for key in where),
            tuple(where.values()),
        ).fetchone()
        return int(row[0])

    def _append_recording(self, tx, series, recording) -> int:
        seq = self._tx_next_seq(tx, "relay_acceptance_recordings", series)
        _insert(tx, "relay_acceptance_recordings", {"series_ap": series, "seq": seq, **recording})
        _update(tx, "relay_series", {"series_ap": series},
                {"acceptance_baseline_json": recording["after_json"]})
        return seq

    @staticmethod
    def _order_row(item, stamp) -> dict:
        if not isinstance(item, Mapping):
            raise RelayInvalidRecord("series orders and flags must be objects")
        kind = _enum(item.get("order_kind"), "order_kind", ("reopen", "hand_up", "stop", "flag"))
        return _fields("relay_series_orders", {
            "order_kind": kind, "piece_id": item.get("piece_id", item.get("piece")),
            "leg_num": item.get("leg_num", item.get("leg")), "ruling_ap": item.get("ruling_ap", item.get("ruling")),
            "check_ap": item.get("check_ap", item.get("check")), "code": item.get("code"),
            "reason": item.get("reason"), "status": item.get("status"), "flag_id": item.get("flag_id", item.get("id")),
            "landing_stop": item.get("landing_stop"), "data_json": item.get("data"),
            "step_up_json": item.get("step_up"), "detail": item.get("detail") or "",
            "recorded_at": item.get("recorded_at", stamp)})

    def _append_order(self, tx, series, order) -> int:
        seq = self._tx_next_seq(tx, "relay_series_orders", series)
        _insert(tx, "relay_series_orders", {"series_ap": series, "seq": seq, **order})
        return seq

    def _replace_flags(self, tx, series, leg_num, orders) -> None:
        tx.execute("DELETE FROM relay_series_orders WHERE series_ap = ? AND leg_num = ? AND order_kind = 'flag'",
                   (series, leg_num))
        for order in orders:
            self._append_order(tx, series, order)

    def _archive_leg(self, tx, series, leg_num, disposition, stamp) -> dict:
        disposition = _enum(disposition, "disposition", ("unstarted", "step_up_deferred"))
        leg = self._tx_leg_row(tx, series, leg_num)
        attempts = [
            _decoded(dict(r)) for r in tx.execute(
                "SELECT * FROM relay_leg_attempts WHERE series_ap = ? AND leg_num = ? ORDER BY leg_num, attempt_num",
                (series, leg_num),
            ).fetchall()
        ]
        seq = self._tx_next_seq(tx, "relay_unstarted_legs", series)
        archived = {
            "series_ap": series, "seq": seq, "leg_num": leg_num, "disposition": disposition,
            "role": leg["role"], "socket_ap": leg["socket_ap"], "header_json": leg["header_json"],
            "agent_list_json": leg["agent_list_json"], "attempts_json": _dump(attempts),
            "start_error": leg["start_error"], "recorded_at": stamp}
        _insert(tx, "relay_unstarted_legs", archived)
        tx.execute("DELETE FROM relay_legs WHERE series_ap = ? AND leg_num = ?", (series, leg_num))
        return archived

    @staticmethod
    def _arguments(arguments: Mapping[str, Any], *, json_fields=(), exclude=()) -> dict:
        ignored = {"self", "series_ap", "leg_num", "check_id", "audit_id", "evaluation_num", "expected_version",
                   "now", *exclude}
        return {(key + "_json" if key in json_fields else key): value
                for key, value in arguments.items() if key not in ignored}

    def _change(self, tx, table: str, series: str, keys: dict, values: dict, stamp: float,
                *, version: bool = True) -> None:
        """Change one already CAS-checked domain row inside the caller's transaction."""
        self._tx_series_row(tx, series)
        _update(tx, table, {"series_ap": series, **keys}, values, version=version)
        if table != "relay_series":
            _update(tx, "relay_series", {"series_ap": series}, {"updated_at": stamp})

    def _mutate(self, table: str, series_ap: str, values: dict, *, keys=None, expected_version=None,
                now=None) -> dict:
        """Private implementation for named single-row CAS operations; never exposed to a consumer."""
        series = canon_ap(series_ap)
        keys = keys or {}
        values = _fields(table, values)
        stamp = self.clock() if now is None else _epoch(now, "now")
        if table == "relay_series":
            values["updated_at"] = stamp
        try:
            with self.store.write("relay") as tx:
                current = self._tx_domain_row(tx, table, series, keys)
                self._check_version(current, expected_version, table)
                self._change(tx, table, series, keys, values, stamp)
                return self._tx_domain_row(tx, table, series, keys)
        except sqlite3.IntegrityError as error:
            raise RelayInvalidRecord(f"invalid relay transition: {error}") from None

    def _tx_domain_row(self, tx, table: str, series: str, keys=None) -> dict:
        arguments = {"series_ap": series, **(keys or {})}
        row = tx.execute(
            f"SELECT * FROM {table} WHERE " + " AND ".join(f"{key} = ?" for key in arguments),
            tuple(arguments.values()),
        ).fetchone()
        if row is None:
            raise RelayNotFound(f"{table} row of {series} does not exist")
        return dict(row)

    @staticmethod
    def _plan_fields(plan_series) -> dict:
        if plan_series is None:
            return {}
        if not isinstance(plan_series, Mapping):
            raise RelayInvalidRecord("plan_series must be an object")
        tests = plan_series.get("tests")
        if tests is None:
            tests = {}
        if not isinstance(tests, Mapping) or not isinstance(tests.get("run", ""), str):
            raise RelayInvalidRecord("plan tests must contain paths and a run string")
        return _fields("relay_series", {
            "plan_push": plan_series.get("push", "none"), "plan_test_run": tests.get("run", ""),
            "plan_allowed_paths_json": _strings(plan_series.get("allowed_paths"), "allowed_paths"),
            "plan_acceptance_files_json": _strings(plan_series.get("acceptance_files"), "acceptance_files"),
            "plan_test_paths_json": _strings(tests.get("paths"), "test paths")})

    @staticmethod
    def _cast_fields(cast) -> dict:
        if cast is None:
            return {}
        if not isinstance(cast, Mapping):
            raise RelayInvalidRecord("cast must be an object")
        values = {}
        for name in ("step_down", "step_up", "piece_check"):
            if name in cast:
                values[f"cast_{name}_json"] = _strings(cast[name], f"cast {name}")
        for name in ("implementer", "finder", "adjudicator"):
            if name in cast:
                values[f"cast_{name}"] = _text(cast[name], f"cast {name}", optional=True)
        return _fields("relay_series", values)

    @classmethod
    def _creation_fields(cls, *, series_num, clause_ap, first_header, credited_head_sha, plan_series,
                         options, cast, audit_sockets, piece_check, initial_git, acceptance_baseline) -> dict:
        values = _fields("relay_series", {"series_num": series_num, "clause_ap": clause_ap,
                                          "first_header_json": first_header, "credited_head_sha": credited_head_sha})
        values.update(cls._plan_fields(plan_series))
        values.update(cls._cast_fields(cast))
        if options is not None:
            if not isinstance(options, Mapping):
                raise RelayInvalidRecord("options must be an object")
            columns = {"legs": "leg_cap", "lump": "lump_mode", "overlap": "overlap_enabled",
                       "round": "round_mode", "then": "then_instruction", "scratch": "scratch_path",
                       "audit": "audit_dock_ap", "audit_deferred": "audit_deferred_flag"}
            values.update(_fields("relay_series", {target: options[key] for key, target in columns.items()
                                                   if key in options}))
        if audit_sockets is not None:
            if not isinstance(audit_sockets, Mapping):
                raise RelayInvalidRecord("audit_sockets must be an object")
            values.update(_fields("relay_series", {
                f"audit_{role}_socket_ap": socket for role, socket in audit_sockets.items()
                if role in ("finder", "adjudicator")}))
        if piece_check is not None:
            if not isinstance(piece_check, Mapping):
                raise RelayInvalidRecord("piece_check must be an object")
            values.update(_fields("relay_series", {
                "piece_check_armed": piece_check.get("armed", True),
                "piece_check_ruling_ap": piece_check.get("ruling"),
                "piece_check_config_json": {key: value for key, value in piece_check.items()
                                            if key not in ("armed", "ruling")}}))
        for prefix, summary in (("initial_git", initial_git), ("acceptance_baseline", acceptance_baseline)):
            if summary is not None:
                if not isinstance(summary, Mapping):
                    raise RelayInvalidRecord(f"{prefix} must be an object")
                values.update(_fields("relay_series", {
                    f"{prefix}_status": summary.get("status"), f"{prefix}_detail": summary.get("detail")}))
                if prefix == "acceptance_baseline":
                    values["acceptance_baseline_json"] = _dump(summary.get("value", summary))
        return values

    @staticmethod
    def _destructive_fields(value) -> dict:
        if value is _UNSET:
            return {}
        if value is None:
            return {"destructive_ruling_ap": None, "destructive_ruling_findings_json": None}
        if not isinstance(value, Mapping) or set(value) != {"ruling", "findings"}:
            raise RelayInvalidRecord("destructive_ruling must contain ruling and findings together")
        return {"destructive_ruling_ap": canon_ap(value["ruling"]),
                "destructive_ruling_findings_json": _strings(value["findings"], "destructive findings")}

    @classmethod
    def _initial_leg_row(cls, leg, stamp) -> dict:
        if not isinstance(leg, Mapping):
            raise RelayInvalidRecord("initial_leg must be an object")
        return {
            "leg_num": _integer(leg.get("leg_num", 1), "leg_num", 1),
            "phase": _enum(leg.get("phase", "build"), "phase", LEG_PHASES),
            "role": normalize_role(leg.get("role", "implementer")),
            "socket_ap": _handle(leg.get("socket_ap", leg.get("socket"))),
            "session_id": _text(leg.get("session_id"), "session_id", optional=True),
            "own_sessions_json": _dump(_session_set(leg.get("session_id"), leg.get("own_sessions", ()))),
            "agent": leg.get("agent", ""), "status": _enum(leg.get("status", "prepared"), "status", LEG_STATUSES),
            "base_sha": leg.get("base_sha", ""), "head_sha": _text(leg.get("head_sha"), "head_sha", optional=True),
            "assigned_pieces_json": _dump(_strings(leg.get("assigned_pieces"), "assigned_pieces")),
            "header_json": _dump(leg["header"]) if leg.get("header") is not None else None,
            "agent_list_json": _dump(_strings(leg.get("agent_list"), "agent_list")),
            "attempt_num": _integer(leg.get("attempt_num", 1), "attempt_num", 1),
            "m1_message_id": (
                None if leg.get("m1_message_id") is None
                else _integer(leg.get("m1_message_id"), "m1_message_id", 1)
            ),
            "back_message_id": (
                None if leg.get("back_message_id") is None
                else _integer(leg.get("back_message_id"), "back_message_id", 1)
            ),
            "started_at": _epoch(leg.get("started_at", stamp), "started_at")}

    @staticmethod
    def _acceptance_row(item: Mapping, stamp: float) -> dict:
        if not isinstance(item, Mapping):
            raise RelayInvalidRecord("acceptance recording must be an object")
        paths = item.get("paths", [])
        if not isinstance(paths, (list, tuple)):
            raise RelayInvalidRecord("acceptance paths must be a list")
        before, after = item.get("before") or {}, item.get("after") or {}
        if not isinstance(before, Mapping) or not isinstance(after, Mapping):
            raise RelayInvalidRecord("acceptance before and after must be objects")
        before, after = dict(before), dict(after)
        if paths and isinstance(paths[0], Mapping):
            names = []
            for path in paths:
                if not isinstance(path, Mapping):
                    raise RelayInvalidRecord("acceptance paths cannot mix strings and objects")
                name = _text(path.get("path"), "acceptance path")
                names.append(name)
                before[name], after[name] = path.get("old_sha256"), path.get("new_sha256")
        else:
            names = _strings(paths, "acceptance paths")
        return {
            "kind": _enum(item.get("kind"), "acceptance kind", ("arming", "P0", "rerecorded")),
            "head_sha": _text(item.get("head_sha"), "head_sha", optional=True),
            "ruling_ap": canon_ap(item["ruling_ap"]) if item.get("ruling_ap") is not None else None,
            "after_leg_num": _integer(item["after_leg_num"], "after_leg_num", 1)
            if item.get("after_leg_num") is not None else None,
            "after_evaluation_num": _integer(item["after_evaluation_num"], "after_evaluation_num", 1)
            if item.get("after_evaluation_num") is not None else None,
            "paths_json": _dump(names), "before_json": _dump(before), "after_json": _dump(after),
            "recorded_at": _epoch(item.get("recorded_at") if item.get("recorded_at") is not None else stamp,
                                  "recorded_at")}

    @staticmethod
    def _piece_columns(piece: Mapping) -> dict:
        return {(key + "_json" if key in ("depends_on", "touches", "tests", "done_when") else key):
                (_dump(value) if key in ("depends_on", "touches", "tests", "done_when") else value)
                for key, value in piece.items()}

    def _check_version(self, row: Mapping[str, Any], expected_version: int | None, what: str) -> None:
        if expected_version is None:
            return
        if isinstance(expected_version, bool) or not isinstance(expected_version, int):
            raise RelayInvalidRecord(f"expected_version is a whole number, not {expected_version!r}")
        if int(row.get("version", 0)) != expected_version:
            raise RelayConflict(f"{what} changed under expected version {expected_version}: nothing written")

    def _tx_series_row(self, tx, series: str) -> dict:
        row = tx.execute("SELECT * FROM relay_series WHERE series_ap = ?", (series,)).fetchone()
        if row is None:
            raise RelayNotFound(f"series {series} does not exist")
        return dict(row)

    def _tx_leg_row(self, tx, series: str, leg_num: int) -> dict:
        row = tx.execute("SELECT * FROM relay_legs WHERE series_ap = ? AND leg_num = ?", (series, leg_num)).fetchone()
        if row is None:
            raise RelayNotFound(f"leg {leg_num} of series {series} does not exist")
        return dict(row)

    def _tx_piece_check_row(self, tx, series: str, check_id: str) -> dict:
        row = tx.execute(
            "SELECT * FROM relay_piece_checks WHERE series_ap = ? AND check_id = ?", (series, check_id)
        ).fetchone()
        if row is None:
            raise RelayNotFound(f"piece check {check_id} of series {series} does not exist")
        return dict(row)

    def _tx_audit_row(self, tx, series: str, audit_id: str) -> dict:
        row = tx.execute(
            "SELECT * FROM relay_audits WHERE series_ap = ? AND audit_id = ?", (series, audit_id)
        ).fetchone()
        if row is None:
            raise RelayNotFound(f"audit {audit_id} of series {series} does not exist")
        return dict(row)

    @staticmethod
    def _standing_line_row(index: int, line: Mapping[str, Any]) -> dict:
        if not isinstance(line, Mapping):
            raise RelayInvalidRecord(f"a standing line is a mapping, not {type(line).__name__}")
        line_id = _text(line.get("line_id"), "line_id")
        ordinal = line.get("ordinal", index)
        if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1:
            raise RelayInvalidRecord(f"a standing line's ordinal is a whole number >= 1, not {ordinal!r}")
        return {"line_id": line_id, "ordinal": ordinal, "binding": _flag(line.get("binding")),
                "text": _text(line.get("text"), "text"), "active": 0 if line.get("active") is False else 1}

    @staticmethod
    def _piece_row(index: int, piece: Mapping[str, Any]) -> dict:
        if not isinstance(piece, Mapping):
            raise RelayInvalidRecord(f"a piece is a mapping, not {type(piece).__name__}")
        piece_id = _text(piece.get("piece_id") or piece.get("id"), "piece_id")
        ordinal = piece.get("ordinal", index)
        if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1:
            raise RelayInvalidRecord(f"a piece's ordinal is a whole number >= 1, not {ordinal!r}")
        risk, route = validate_piece_risk_route(piece.get("risk"), piece.get("route"))
        size = piece.get("size")
        if size is None:
            size = {}
        if not isinstance(size, Mapping):
            raise RelayInvalidRecord("piece size must be an object")
        for key in ("depends_on", "after", "touches", "tests"):
            value = piece.get(key)
            if value is not None and not isinstance(value, (list, tuple)):
                raise RelayInvalidRecord(f"piece {key} must be a list")
        policy = piece.get("check_policy", piece.get("check"))
        if policy is not None:
            policy = _enum(policy, "check_policy", CHECK_POLICIES)
        state = piece.get("state") or "open"
        return {"piece_id": piece_id, "ordinal": ordinal, "risk": risk, "route": route, "check_policy": policy,
                "depends_on": _strings(piece.get("depends_on", piece.get("after")), "depends_on"),
                "touches": _strings(piece.get("touches"), "touches"), "tests": _strings(piece.get("tests"), "tests"),
                "done_when": _done_when(piece.get("done_when")),
                "size_calls": _integer(size.get("calls", 0), "size calls"),
                "size_land_by": _integer(size.get("land_by", 0), "size land_by"),
                "state": _enum(state, "state", PIECE_STATES)}

    @staticmethod
    def _ref_row(index: int, ref: Mapping[str, Any]) -> dict:
        if not isinstance(ref, Mapping):
            raise RelayInvalidRecord(f"a ref is a mapping, not {type(ref).__name__}")
        seq = ref.get("seq", index)
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            raise RelayInvalidRecord(f"a ref's seq is a whole number >= 1, not {seq!r}")
        return {"seq": seq, "ref_kind": _enum(ref.get("ref_kind"), "ref_kind", REF_KINDS),
                "line_id": None if ref.get("line_id") is None else str(ref.get("line_id")),
                "piece_id": None if ref.get("piece_id") is None else str(ref.get("piece_id")),
                "detail": _text(ref.get("detail"), "detail")}

    @staticmethod
    def _work_order_row(index: int, item: Mapping[str, Any]) -> dict:
        if not isinstance(item, Mapping):
            raise RelayInvalidRecord(f"a work order item is a mapping, not {type(item).__name__}")
        item_id = _text(item.get("item_id") or item.get("id"), "item_id")
        status = item.get("status") or "open"
        return {"item_id": item_id,
                "piece_id": None if item.get("piece_id") is None else str(item.get("piece_id")),
                "severity": _enum(item.get("severity"), "severity", SEVERITIES),
                "status": _enum(status, "status", WORK_ORDER_STATUSES),
                "summary": _text(item.get("summary"), "summary")}


__all__ = [
    "RelayConflict",
    "RelayError",
    "RelayInvalidRecord",
    "RelayLegacyFormat",
    "RelayNotFound",
    "RelayStore",
]
