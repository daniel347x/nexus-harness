"""The series relay's one writer and its read surface (Tail Packet 3 §4.3): ``RelayStore`` over the ``relay_*`` tables.

What a caller learns:

- ``RelayStore(store, *, clock=time.time)``: the sole owner of ``relay_meta`` and the ten physical ``relay_*``
  tables. Every mutation runs inside ONE ``store.write("relay")`` transaction, emits its ``RELAY_KINDS`` fact in that
  same transaction and returns the written row as a plain ``dict``; a compare-and-set ``expected_version`` that does
  not match raises ``RelayConflict`` and the enclosing transaction rolls back wholly.
- The cutover gate: ``is_migrated(store)`` / ``require_migrated(store)`` over ``relay_meta['migrated_at']``. Every
  mutating method calls ``require_migrated`` first, so a pre-migration write fails closed with ``RelayNotMigrated``
  (``code='relay_migration_pending'``, exit 75) and zero rows.
- The read helpers (``get_series``, ``list_series``, ``list_legs``, ``list_audits``, ``owner_is_alive``,
  ``current_owner_witness``) are static and work on a writable ``Store`` or a ``Store.reader()`` alike, with zero
  SQL ``json_extract``: every JSON column is either written and read whole, or never read here at all.
- Owner liveness is ``scripts/proc_witness.py``'s witness (pid, kernel start ticks, boot id), never a raw
  ``/proc/<pid>/stat`` read: a migrated legacy row carries ``owner_boot_id = NULL`` and therefore never claims a
  live owner, and a new owner writes the full triple from ``current_owner_witness()``.
- The two renderers (``render_series_report_markdown``, ``render_leg_markdown``) are pure one-way: text from rows,
  never a Workflowy call and never a write.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..store import StoreError, Store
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
    RECORD_FORMATS,
    REF_KINDS,
    ROLES,
    SERIES_STATES,
    SEVERITIES,
    TEST_SCOPES,
    WORK_ORDER_STATUSES,
    canon_ap,
    ensure,
    normalize_confidence,
    normalize_role,
    normalize_verdict,
    validate_piece_risk_route,
)

MIGRATED_KEY = "migrated_at"


class RelayError(StoreError):
    """The base of every ``engine.relay`` failure: the series relay's domain error, said plainly."""


class RelayNotMigrated(RelayError):
    """The relay records are not migrated yet (``relay_meta['migrated_at']`` unset): every writer refuses with zero
    side effects (CLI exit 75, ``code='relay_migration_pending'``), never an empty answer."""

    code = "relay_migration_pending"
    exit_code = 75


class RelayConflict(RelayError):
    """A compare-and-set version mismatch or an illegal transition: the enclosing transaction rolls back."""

    code = "conflict"


class RelayNotFound(RelayError, LookupError):
    """A series, piece, leg, check or audit that does not exist."""

    code = "not_found"


class RelayInvalidRecord(RelayError, ValueError):
    """A malformed handle, enum, timestamp or JSON payload; raised before any transaction opens."""

    code = "invalid_record"


class RelayOwnerAlive(RelayError):
    """A live relay owner (a held legacy ``.lock`` or a live recorded boot witness): nothing was written."""

    code = "relay_owner_alive"


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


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
    """The leg's every session, deduplicated in order: the current one first, then the legacy list."""
    ordered: list[str] = []
    for candidate in ([session_id] if session_id else []) + _strings(own_sessions, "own_sessions"):
        if candidate and candidate not in ordered:
            ordered.append(candidate)
    return ordered


# @beacon[
#   id=engine-relay@RelayStore,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Sole CAS SQLite writer for all 10 relay_* tables under Store.MODULES "relay", with proc_witness owner_boot_id liveness, finish/resume/interim_return transitions, and one-way renderers.,
# ]
class RelayStore:
    """Sole CAS writer for the ten physical ``relay_*`` tables under ``Store.MODULES``'s ``"relay"`` module."""

    MIGRATED_KEY = MIGRATED_KEY

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock
        if not getattr(store, "read_only", False):
            ensure(store)

    # ------------------------------------------------------------------ the cutover gate

    @staticmethod
    def is_migrated(store: Store) -> bool:
        try:
            rows = store.read("SELECT value FROM relay_meta WHERE key = ?", (MIGRATED_KEY,))
        except sqlite3.OperationalError:   # the relay schema is not admitted yet: never migrated
            return False
        if not rows:
            return False
        try:
            value = float(rows[0][0])
        except (TypeError, ValueError):
            return False
        return math.isfinite(value)

    @staticmethod
    def require_migrated(store: Store) -> str:
        """``relay_meta['migrated_at']`` as recorded, or ``RelayNotMigrated`` with zero side effects."""
        try:
            rows = store.read("SELECT value FROM relay_meta WHERE key = ?", (MIGRATED_KEY,))
        except sqlite3.OperationalError:
            rows = []
        if rows and str(rows[0][0] or "").strip():
            return str(rows[0][0])
        raise RelayNotMigrated("relay records are not migrated yet (relay_meta['migrated_at'] unset)")

    # ------------------------------------------------------------------ readers (static, zero writes)

    @staticmethod
    def get_series(store: Store, series_ap: str) -> dict | None:
        rows = store.read("SELECT * FROM relay_series WHERE series_ap = ?", (canon_ap(series_ap),))
        return dict(rows[0]) if rows else None

    @staticmethod
    def list_series(store: Store, *, program_ap: str | None = None, state: str | None = None,
                    limit: int = 20) -> list[dict]:
        sql = "SELECT * FROM relay_series"
        where: list[str] = []
        args: list[Any] = []
        if program_ap is not None:
            where.append("program_ap = ?")
            args.append(canon_ap(program_ap))
        if state is not None:
            where.append("state = ?")
            args.append(_enum(state, "state", SERIES_STATES))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, series_ap LIMIT ?"
        args.append(max(1, int(limit)))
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
    def owner_is_alive(row: Mapping[str, Any] | None, *, current_boot_id: str | None = None) -> bool:
        """Whether a series row's recorded owner is that same live process now (a migrated row with no boot id: no)."""
        if row is None:
            return False
        data = dict(row) if not isinstance(row, Mapping) else row
        pid, start, boot = data.get("owner_pid"), data.get("owner_start"), data.get("owner_boot_id")
        if pid is None or boot is None:
            return False
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return False
        from proc_witness import witness_matches
        witness = {"pid": pid, "start_ticks": start, "boot_id": boot}
        return witness_matches(witness, current_boot_id=current_boot_id) is True

    @staticmethod
    def current_owner_witness() -> tuple[int, str, str]:
        """This process's own witness as the three owner columns: ``(pid, start_ticks, boot_id)``."""
        from proc_witness import proc_witness
        witness = proc_witness(os.getpid())
        if witness is None or witness.get("boot_id") is None:
            raise RelayError("this process has no /proc witness (not a live Linux process): no owner can be recorded")
        return (int(witness["pid"]), str(witness["start_ticks"]), str(witness["boot_id"]))

    # ------------------------------------------------------------------ the series root

    def create_series(self, series_ap: str, *, program_ap: str, standing_prompt_ap: str,
                      standing_prompt_sha256: str, worktree_path: str, scratch_path: str | None = None,
                      branch: str, base_sha: str, head_sha: str, unit_ap: str | None = None,
                      lump_with_ap: str | None = None, record_format: int = 3, state: str = "running",
                      owner_pid: int | None = None, owner_start: str | None = None,
                      owner_boot_id: str | None = None, evidence_home_ap: str | None = None,
                      config: Mapping[str, Any] | None = None, standing_lines: Sequence[Mapping[str, Any]] = (),
                      pieces: Sequence[Mapping[str, Any]] = (), started_at: float | None = None) -> dict:
        """One series root with its standing lines and its piece plan, in ONE transaction."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        program = canon_ap(program_ap)
        prompt_ap = canon_ap(standing_prompt_ap)
        unit = canon_ap(unit_ap) if unit_ap is not None else None
        lump = canon_ap(lump_with_ap) if lump_with_ap is not None else None
        home = canon_ap(evidence_home_ap) if evidence_home_ap is not None else None
        if isinstance(record_format, bool) or record_format not in RECORD_FORMATS:
            raise RelayInvalidRecord(f"record_format is one of {', '.join(map(str, RECORD_FORMATS))}, "
                                     f"not {record_format!r}")
        state = _enum(state, "state", SERIES_STATES)
        digest = _text(standing_prompt_sha256, "standing_prompt_sha256")
        worktree = _text(worktree_path, "worktree_path")
        scratch = _text(scratch_path, "scratch_path") if scratch_path is not None else None
        branch = _text(branch, "branch")
        base = _text(base_sha, "base_sha")
        head = _text(head_sha, "head_sha")
        if owner_start is not None:
            owner_start = str(owner_start)
        owner_pid = None if owner_pid is None else int(owner_pid)
        start = self.clock() if started_at is None else _epoch(started_at, "started_at")
        try:
            config_json = _dump(dict(config or {}))
        except (TypeError, ValueError) as error:
            raise RelayInvalidRecord(f"config is JSON-serializable ({error})") from None
        lines = [self._standing_line_row(index, line) for index, line in enumerate(standing_lines, 1)]
        plan = [self._piece_row(index, piece) for index, piece in enumerate(pieces, 1)]
        with self.store.write("relay") as tx:
            if self.store.read("SELECT 1 FROM relay_series WHERE series_ap = ?", (series,)):
                raise RelayConflict(f"series {series} already exists")
            tx.execute(
                "INSERT INTO relay_series(series_ap, program_ap, unit_ap, standing_prompt_ap, standing_prompt_sha256, "
                "worktree_path, scratch_path, branch, base_sha, head_sha, lump_with_ap, record_format, state, "
                "owner_pid, owner_start, owner_boot_id, evidence_home_ap, config_json, started_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (series, program, unit, prompt_ap, digest, worktree, scratch, branch, base, head, lump,
                 int(record_format), state, owner_pid, owner_start, owner_boot_id, home, config_json, start, start))
            for line in lines:
                tx.execute(
                    "INSERT INTO relay_standing_lines(series_ap, line_id, ordinal, binding, text, active) "
                    "VALUES (?,?,?,?,?,?)",
                    (series, line["line_id"], line["ordinal"], line["binding"], line["text"], line["active"]))
            for piece in plan:
                tx.execute(
                    "INSERT INTO relay_pieces(series_ap, piece_id, ordinal, risk, route, check_policy, "
                    "depends_on_json, done_when_json, state, spills, step_up_pending, step_up_reason, reopen_count) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (series, piece["piece_id"], piece["ordinal"], piece["risk"], piece["route"],
                     piece["check_policy"], _dump(piece["depends_on"]), _dump(piece["done_when"]), piece["state"],
                     0, 0, None, 0))
            tx.event("relay.series_changed", at=start, program=program, subject=series, state=state)
            return self._series_row(series)

    def finish_series(self, series_ap: str, *, state: str = "series_done", outcome_code: int, outcome_reason: str,
                      outcome_detail: str | None = "", outcome_landing_stop: str | None = None,
                      stop_reason: str | None = None, report_ap: str | None = None, report_error: str | None = None,
                      finished_at: float | None = None, expected_version: int | None = None) -> dict:
        """The terminal outcome: state, ``outcome_*``, report and the cleared owner, in ONE transaction."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        state = _enum(state, "state", SERIES_STATES)
        if isinstance(outcome_code, bool) or outcome_code not in OUTCOME_CODES:
            raise RelayInvalidRecord(f"outcome_code is one of {', '.join(map(str, OUTCOME_CODES))}, "
                                     f"not {outcome_code!r}")
        reason = _text(outcome_reason, "outcome_reason")
        detail = None if outcome_detail is None else str(outcome_detail)
        landing = None if outcome_landing_stop is None else _enum(
            outcome_landing_stop, "outcome_landing_stop", OUTCOME_LANDING_STOPS)
        report = canon_ap(report_ap) if report_ap is not None else None
        now = _epoch(finished_at, "finished_at") if finished_at is not None else self.clock()
        with self.store.write("relay") as tx:
            row = self._series_row(series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET state = ?, outcome_code = ?, outcome_reason = ?, outcome_detail = ?, "
                "outcome_landing_stop = ?, stop_reason = ?, report_ap = ?, report_error = ?, finished_at = ?, "
                "owner_pid = NULL, owner_start = NULL, owner_boot_id = NULL, updated_at = ?, version = version + 1 "
                "WHERE series_ap = ?",
                (state, int(outcome_code), reason, detail, landing, stop_reason, report, report_error, now, now,
                 series))
            tx.event("relay.series_changed", at=now, program=row["program_ap"], subject=series, state=state,
                     outcome_code=int(outcome_code))
            return self._series_row(series)

    def resume_series(self, series_ap: str, *, state: str = "running", owner_pid: int | None = None,
                      owner_start: str | None = None, owner_boot_id: str | None = None,
                      head_sha: str | None = None, now: float | None = None,
                      expected_version: int | None = None) -> dict:
        """Clear the terminal fields, keep ``finished_at`` as the prior stop, and install the new owner."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        state = _enum(state, "state", SERIES_STATES)
        if owner_start is not None:
            owner_start = str(owner_start)
        pid = None if owner_pid is None else int(owner_pid)
        head = None if head_sha is None else _text(head_sha, "head_sha")
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            row = self._series_row(series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET state = ?, outcome_code = NULL, outcome_reason = NULL, "
                "outcome_detail = NULL, outcome_landing_stop = NULL, report_ap = NULL, report_error = NULL, "
                "stop_reason = NULL, owner_pid = ?, owner_start = ?, owner_boot_id = ?, "
                "head_sha = COALESCE(?, head_sha), updated_at = ?, version = version + 1 WHERE series_ap = ?",
                (state, pid, owner_start, owner_boot_id, head, stamp, series))
            tx.event("relay.series_changed", at=stamp, program=row["program_ap"], subject=series, state=state,
                     resumed=True)
            return self._series_row(series)

    def set_interim_return(self, series_ap: str, *, reason: str = "audit_running", report_ap: str | None = None,
                           consumed: bool = False, now: float | None = None,
                           expected_version: int | None = None) -> dict:
        """The interim return a ``wait`` reads: its reason, its report and whether it was consumed."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        why = _text(reason, "reason")
        report = canon_ap(report_ap) if report_ap is not None else None
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            row = self._series_row(series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET interim_outcome_reason = ?, interim_report_ap = ?, interim_consumed = ?, "
                "updated_at = ?, version = version + 1 WHERE series_ap = ?",
                (why, report, _flag(consumed), stamp, series))
            tx.event("relay.series_changed", at=stamp, program=row["program_ap"], subject=series,
                     interim_reason=why)
            return self._series_row(series)

    def consume_interim_return(self, series_ap: str, *, now: float | None = None,
                               expected_version: int | None = None) -> dict:
        """Flip ``interim_consumed`` to 1 (atomically with the series' own CAS)."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        stamp = self.clock() if now is None else _epoch(now, "now")
        with self.store.write("relay") as tx:
            row = self._series_row(series)
            self._check_version(row, expected_version, f"series {series}")
            tx.execute(
                "UPDATE relay_series SET interim_consumed = 1, updated_at = ?, version = version + 1 "
                "WHERE series_ap = ?", (stamp, series))
            tx.event("relay.series_changed", at=stamp, program=row["program_ap"], subject=series,
                     interim_consumed=True)
            return self._series_row(series)

    # ------------------------------------------------------------------ pieces

    def update_piece(self, series_ap: str, piece_id: str, *, state: str | None = None, spills: int | None = None,
                     step_up_pending: bool | None = None, step_up_reason: str | None = None,
                     reopen_count: int | None = None, now: float | None = None,
                     expected_version: int | None = None) -> dict:
        """One piece's state, its spill count and its step-up flag, compare-and-set on the piece's version."""
        self.require_migrated(self.store)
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
            row = self._series_row(series)
            rows = self.store.read("SELECT * FROM relay_pieces WHERE series_ap = ? AND piece_id = ?", (series, piece))
            if not rows:
                raise RelayNotFound(f"piece {piece} of series {series} does not exist")
            current = dict(rows[0])
            self._check_version(current, expected_version, f"piece {piece} of series {series}")
            tx.execute(
                "UPDATE relay_pieces SET state = COALESCE(?, state), spills = COALESCE(?, spills), "
                "step_up_pending = COALESCE(?, step_up_pending), step_up_reason = COALESCE(?, step_up_reason), "
                "reopen_count = COALESCE(?, reopen_count), version = version + 1 "
                "WHERE series_ap = ? AND piece_id = ?",
                (new_state, spills, None if step_up_pending is None else _flag(step_up_pending), step_up_reason,
                 reopen_count, series, piece))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            tx.event("relay.series_changed", at=stamp, program=row["program_ap"], subject=series, piece_id=piece,
                     state=new_state)
            return dict(self.store.read("SELECT * FROM relay_pieces WHERE series_ap = ? AND piece_id = ?",
                                        (series, piece))[0])

    # ------------------------------------------------------------------ legs and hand-ups

    def open_leg(self, series_ap: str, *, leg_num: int, phase: str = "build", role: str, socket_ap: str,
                 session_id: str | None = None, own_sessions: Sequence[str] = (), agent: str,
                 assigned_pieces: Sequence[str] = (), status: str = "running", base_sha: str,
                 head_sha: str | None = None, started_at: float | None = None) -> dict:
        """One leg, with every session it opened or adopted recorded in its own value-set column."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        if isinstance(leg_num, bool) or not isinstance(leg_num, int) or leg_num < 1:
            raise RelayInvalidRecord(f"leg_num is a whole number >= 1, not {leg_num!r}")
        phase = _enum(phase, "phase", LEG_PHASES)
        normalized_role = normalize_role(role)
        socket = canon_ap(socket_ap)
        if session_id is not None:
            session_id = _text(session_id, "session_id")
        sessions = _session_set(session_id, own_sessions)
        who = _text(agent, "agent")
        pieces = _strings(assigned_pieces, "assigned_pieces")
        status = _enum(status, "status", LEG_STATUSES)
        base = _text(base_sha, "base_sha")
        head = None if head_sha is None else _text(head_sha, "head_sha")
        start = self.clock() if started_at is None else _epoch(started_at, "started_at")
        with self.store.write("relay") as tx:
            row = self._series_row(series)
            if self.store.read("SELECT 1 FROM relay_legs WHERE series_ap = ? AND leg_num = ?", (series, leg_num)):
                raise RelayConflict(f"leg {leg_num} of series {series} already exists")
            tx.execute(
                "INSERT INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, session_id, own_sessions_json, "
                "agent, assigned_pieces_json, status, base_sha, head_sha, started_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (series, leg_num, phase, normalized_role, socket, session_id, _dump(sessions), who,
                 _dump(pieces), status, base, head, start))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (start, series))
            tx.event("relay.leg_changed", at=start, program=row["program_ap"], subject=series, leg_num=leg_num,
                     status=status)
            return self._leg_row(series, leg_num)

    def update_leg(self, series_ap: str, leg_num: int, *, status: str | None = None, session_id: str | None = None,
                   own_sessions: Sequence[str] | None = None, head_sha: str | None = None,
                   ended_at: float | None = None, expected_version: int | None = None) -> dict:
        """One leg's status, its newly seen sessions and its head, compare-and-set on the leg's version."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        new_status = None if status is None else _enum(status, "status", LEG_STATUSES)
        if session_id is not None:
            session_id = _text(session_id, "session_id")
        head = None if head_sha is None else _text(head_sha, "head_sha")
        end = None if ended_at is None else _epoch(ended_at, "ended_at")
        with self.store.write("relay") as tx:
            program = self._series_row(series)["program_ap"]
            row = self._leg_row(series, leg_num)
            self._check_version(row, expected_version, f"leg {leg_num} of series {series}")
            sessions = _session_set(row.get("session_id"),
                                    json.loads(row.get("own_sessions_json") or "[]"))
            for candidate in ([session_id] if session_id else []) + _strings(own_sessions or (), "own_sessions"):
                if candidate and candidate not in sessions:
                    sessions.append(candidate)
            tx.execute(
                "UPDATE relay_legs SET status = COALESCE(?, status), session_id = COALESCE(?, session_id), "
                "own_sessions_json = ?, head_sha = COALESCE(?, head_sha), ended_at = COALESCE(?, ended_at), "
                "version = version + 1 WHERE series_ap = ? AND leg_num = ?",
                (new_status, session_id, _dump(sessions), head, end, series, leg_num))
            stamp = self.clock()
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            tx.event("relay.leg_changed", at=stamp, program=program, subject=series,
                     leg_num=leg_num, status=new_status)
            return self._leg_row(series, leg_num)

    def record_handup(self, series_ap: str, leg_num: int, *, attempt: int | None = None, landing: str,
                      confidence: str, flag: str = "none", head_sha: str, base_sha: str,
                      leg_status: str = "credited", pieces_done: Sequence[str] = (), piece_open: str | None = None,
                      next_step: str | None = None, evidence_path: str | None = None,
                      evidence_sha256: str | None = None, refs: Sequence[Mapping[str, Any]] = (),
                      recorded_at: float | None = None) -> dict:
        """One attempt's structured hand-up and its refs; a credited hand-up moves the series' head."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        landing = _enum(landing, "landing", LANDINGS)
        confidence = normalize_confidence(confidence)
        flag = _enum(flag, "flag", FLAGS)
        status = _enum(leg_status, "leg_status", HANDUP_LEG_STATUSES)
        head = _text(head_sha, "head_sha")
        base = _text(base_sha, "base_sha")
        done = _strings(pieces_done, "pieces_done")
        if attempt is not None and (isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1):
            raise RelayInvalidRecord(f"attempt is a whole number >= 1, not {attempt!r}")
        refs_rows = [self._ref_row(index, ref) for index, ref in enumerate(refs, 1)]
        stamp = self.clock() if recorded_at is None else _epoch(recorded_at, "recorded_at")
        with self.store.write("relay") as tx:
            program = self._series_row(series)["program_ap"]
            row = self._leg_row(series, leg_num)
            if attempt is None:
                attempt = int(self.store.read(
                    "SELECT COALESCE(MAX(attempt), 0) + 1 FROM relay_leg_handups WHERE series_ap = ? AND leg_num = ?",
                    (series, leg_num))[0][0])
            tx.execute(
                "INSERT INTO relay_leg_handups(series_ap, leg_num, attempt, landing, confidence, flag, head_sha, "
                "base_sha, leg_status, pieces_done_json, piece_open, next_step, evidence_path, evidence_sha256, "
                "recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (series, leg_num, attempt, landing, confidence, flag, head, base, status, _dump(done), piece_open,
                 next_step, evidence_path, evidence_sha256, stamp))
            for ref in refs_rows:
                tx.execute(
                    "INSERT INTO relay_leg_refs(series_ap, leg_num, attempt, seq, ref_kind, line_id, piece_id, detail) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (series, leg_num, attempt, ref["seq"], ref["ref_kind"], ref["line_id"], ref["piece_id"],
                     ref["detail"]))
            if status == "credited":
                tx.execute("UPDATE relay_series SET head_sha = ?, updated_at = ? WHERE series_ap = ?",
                           (head, stamp, series))
            tx.execute("UPDATE relay_legs SET head_sha = COALESCE(?, head_sha) WHERE series_ap = ? AND leg_num = ?",
                       (head, series, leg_num))
            tx.event("relay.leg_changed", at=stamp, program=program, subject=series,
                     leg_num=leg_num, landing=landing, leg_status=status)
            return dict(self.store.read(
                "SELECT * FROM relay_leg_handups WHERE series_ap = ? AND leg_num = ? AND attempt = ?",
                (series, leg_num, attempt))[0])

    # ------------------------------------------------------------------ delegated piece checks

    def open_piece_check(self, series_ap: str, *, check_id: str, piece_id: str, leg_num: int, phase: str = "open",
                         socket_ap: str | None = None, session_id: str | None = None, agent: str | None = None,
                         note: str | None = None, opened_at: float | None = None) -> dict:
        """One delegated piece check, opened by its implementation leg."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        check = _text(check_id, "check_id")
        piece = _text(piece_id, "piece_id")
        if isinstance(leg_num, bool) or not isinstance(leg_num, int) or leg_num < 1:
            raise RelayInvalidRecord(f"leg_num is a whole number >= 1, not {leg_num!r}")
        phase = _enum(phase, "phase", CHECK_PHASES)
        socket = canon_ap(socket_ap) if socket_ap is not None else None
        start = self.clock() if opened_at is None else _epoch(opened_at, "opened_at")
        with self.store.write("relay") as tx:
            row = self._series_row(series)
            if self.store.read("SELECT 1 FROM relay_piece_checks WHERE series_ap = ? AND check_id = ?",
                               (series, check)):
                raise RelayConflict(f"piece check {check} of series {series} already exists")
            tx.execute(
                "INSERT INTO relay_piece_checks(series_ap, check_id, piece_id, leg_num, phase, socket_ap, session_id, "
                "agent, note, opened_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (series, check, piece, leg_num, phase, socket, session_id, agent, note, start))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (start, series))
            tx.event("relay.piece_check_changed", at=start, program=row["program_ap"], subject=series,
                     check_id=check, phase=phase)
            return self._piece_check_row(series, check)

    def submit_piece_check(self, series_ap: str, check_id: str, *, verdict: str, phase: str = "applied",
                           note: str | None = None, applied_at: float | None = None,
                           expected_version: int | None = None) -> dict:
        """One check's typed verdict and its applied phase, compare-and-set on the check's version."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        check = _text(check_id, "check_id")
        verdict = _enum(verdict, "verdict", CHECK_VERDICTS)
        phase = _enum(phase, "phase", CHECK_PHASES)
        stamp = self.clock() if applied_at is None else _epoch(applied_at, "applied_at")
        with self.store.write("relay") as tx:
            program = self._series_row(series)["program_ap"]
            row = self._piece_check_row(series, check)
            self._check_version(row, expected_version, f"piece check {check} of series {series}")
            tx.execute(
                "UPDATE relay_piece_checks SET verdict = ?, phase = ?, note = COALESCE(?, note), applied_at = ?, "
                "version = version + 1 WHERE series_ap = ? AND check_id = ?",
                (verdict, phase, note, stamp, series, check))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            tx.event("relay.piece_check_changed", at=stamp, program=program, subject=series,
                     check_id=check, verdict=verdict)
            return self._piece_check_row(series, check)

    # ------------------------------------------------------------------ audits

    def open_audit(self, series_ap: str, *, audit_id: str, role: str, socket_ap: str,
                   session_id: str | None = None, prescreen_run_id: str | None = None,
                   finder_state: str | None = None, started_at: float | None = None) -> dict:
        """One audit seat (the finder or the adjudicator), opened with its socket and its optional state."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        audit = _text(audit_id, "audit_id")
        role = _enum(role, "role", AUDIT_ROLES)
        socket = canon_ap(socket_ap)
        state = None if finder_state is None else _enum(finder_state, "finder_state", FINDER_STATES)
        start = self.clock() if started_at is None else _epoch(started_at, "started_at")
        with self.store.write("relay") as tx:
            row = self._series_row(series)
            if self.store.read("SELECT 1 FROM relay_audits WHERE series_ap = ? AND audit_id = ?", (series, audit)):
                raise RelayConflict(f"audit {audit} of series {series} already exists")
            tx.execute(
                "INSERT INTO relay_audits(series_ap, audit_id, role, socket_ap, session_id, prescreen_run_id, "
                "finder_state, started_at) VALUES (?,?,?,?,?,?,?,?)",
                (series, audit, role, socket, session_id, prescreen_run_id, state, start))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (start, series))
            tx.event("relay.audit_changed", at=start, program=row["program_ap"], subject=series, audit_id=audit,
                     role=role)
            return self._audit_row(series, audit)

    def complete_finder(self, series_ap: str, audit_id: str, *, finder_state: str = "complete",
                        finished_at: float | None = None, expected_version: int | None = None) -> dict:
        """The finder's own state change (complete, partial or failed), compare-and-set on the audit's version."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        audit = _text(audit_id, "audit_id")
        state = _enum(finder_state, "finder_state", FINDER_STATES)
        stamp = self.clock() if finished_at is None else _epoch(finished_at, "finished_at")
        with self.store.write("relay") as tx:
            program = self._series_row(series)["program_ap"]
            row = self._audit_row(series, audit)
            self._check_version(row, expected_version, f"audit {audit} of series {series}")
            tx.execute(
                "UPDATE relay_audits SET finder_state = ?, finished_at = ?, version = version + 1 "
                "WHERE series_ap = ? AND audit_id = ?", (state, stamp, series, audit))
            tx.execute("UPDATE relay_series SET updated_at = ? WHERE series_ap = ?", (stamp, series))
            tx.event("relay.audit_changed", at=stamp, program=program, subject=series,
                     audit_id=audit, finder_state=state)
            return self._audit_row(series, audit)

    def record_audit_verdict(self, series_ap: str, audit_id: str, *, verdict: str, confidence: str,
                             verdict_ap: str | None = None, work_order_items: Sequence[Mapping[str, Any]] = (),
                             finished_at: float | None = None, expected_version: int | None = None) -> dict:
        """The adjudicator's verdict, its confidence and the Work Order it raised, in ONE transaction."""
        self.require_migrated(self.store)
        series = canon_ap(series_ap)
        audit = _text(audit_id, "audit_id")
        verdict = normalize_verdict(verdict)
        confidence = normalize_confidence(confidence)
        verdict_handle = canon_ap(verdict_ap) if verdict_ap is not None else None
        items = [self._work_order_row(index, item) for index, item in enumerate(work_order_items, 1)]
        stamp = self.clock() if finished_at is None else _epoch(finished_at, "finished_at")
        with self.store.write("relay") as tx:
            program = self._series_row(series)["program_ap"]
            row = self._audit_row(series, audit)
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
            tx.event("relay.audit_changed", at=stamp, program=program, subject=series,
                     audit_id=audit, verdict=verdict)
            return self._audit_row(series, audit)

    # ------------------------------------------------------------------ test runs

    def record_test_run(self, series_ap: str, *, run_id: str, leg_num: int | None = None, scope_kind: str,
                        test_selector: str, exit_code: int, passed: int = 0, failed: int = 0, errors: int = 0,
                        duration_s: float = 0.0, artifact_path: str | None = None,
                        artifact_sha256: str | None = None, recorded_at: float | None = None) -> dict:
        """One recorded test run: its selector, its counts and its artifact's hash (no event: a measurement)."""
        self.require_migrated(self.store)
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
            self._series_row(series)
            if self.store.read("SELECT 1 FROM relay_test_runs WHERE run_id = ?", (run,)):
                raise RelayConflict(f"test run {run} is already recorded")
            tx.execute(
                "INSERT INTO relay_test_runs(run_id, series_ap, leg_num, scope_kind, test_selector, exit_code, "
                "passed, failed, errors, duration_s, artifact_path, artifact_sha256, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run, series, leg_num, scope, selector, int(exit_code), int(passed), int(failed), int(errors),
                 duration, artifact_path, artifact_sha256, stamp))
            return dict(self.store.read("SELECT * FROM relay_test_runs WHERE run_id = ?", (run,))[0])

    # ------------------------------------------------------------------ pure one-way renderers

    @staticmethod
    def render_series_report_markdown(row: Mapping[str, Any], *, pieces: Sequence[Mapping[str, Any]] = (),
                                      legs: Sequence[Mapping[str, Any]] = (),
                                      audits: Sequence[Mapping[str, Any]] = ()) -> str:
        """One series as its report's Markdown, from rows alone: state, roots, outcome and the three child tables."""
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

    # ------------------------------------------------------------------ internals

    def _check_version(self, row: Mapping[str, Any], expected_version: int | None, what: str) -> None:
        if expected_version is None:
            return
        if isinstance(expected_version, bool) or not isinstance(expected_version, int):
            raise RelayInvalidRecord(f"expected_version is a whole number, not {expected_version!r}")
        if int(row.get("version", 0)) != expected_version:
            raise RelayConflict(f"{what} changed under expected version {expected_version}: nothing written")

    def _series_row(self, series: str) -> dict:
        rows = self.store.read("SELECT * FROM relay_series WHERE series_ap = ?", (series,))
        if not rows:
            raise RelayNotFound(f"series {series} does not exist")
        return dict(rows[0])

    def _leg_row(self, series: str, leg_num: int) -> dict:
        rows = self.store.read("SELECT * FROM relay_legs WHERE series_ap = ? AND leg_num = ?", (series, leg_num))
        if not rows:
            raise RelayNotFound(f"leg {leg_num} of series {series} does not exist")
        return dict(rows[0])

    def _piece_check_row(self, series: str, check_id: str) -> dict:
        rows = self.store.read("SELECT * FROM relay_piece_checks WHERE series_ap = ? AND check_id = ?",
                               (series, check_id))
        if not rows:
            raise RelayNotFound(f"piece check {check_id} of series {series} does not exist")
        return dict(rows[0])

    def _audit_row(self, series: str, audit_id: str) -> dict:
        rows = self.store.read("SELECT * FROM relay_audits WHERE series_ap = ? AND audit_id = ?", (series, audit_id))
        if not rows:
            raise RelayNotFound(f"audit {audit_id} of series {series} does not exist")
        return dict(rows[0])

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
        policy = piece.get("check_policy")
        if policy is not None:
            policy = _enum(policy, "check_policy", CHECK_POLICIES)
        state = piece.get("state") or "open"
        return {"piece_id": piece_id, "ordinal": ordinal, "risk": risk, "route": route, "check_policy": policy,
                "depends_on": _strings(piece.get("depends_on"), "depends_on"),
                "done_when": _strings(piece.get("done_when"), "done_when"),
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
    "MIGRATED_KEY", "RelayConflict", "RelayError", "RelayInvalidRecord", "RelayNotFound", "RelayNotMigrated",
    "RelayOwnerAlive", "RelayStore",
]
