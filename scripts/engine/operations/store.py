"""Single-owner short-transaction writers for the kept `operations` Store module (F8, Design §5.1 & §11.5).

Every writer executes strictly inside its own short SQLite transaction (`Store.write("operations")`,
`Store.write(("operations", "state"))`, or `Store.write(stand_down_write_modules())`), validates
every argument loudly with zero silent defaults, enforces I-3 caller or kernel-unit attestation,
and never holds a SQLite transaction across external, NEXUS, file-hash, or restart I/O.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import json
import math
import sqlite3
import time
from typing import Any

from .. import identity
from ..identity import IdentityRefused
from ..room import Room, _ap_handle
from ..state import StateRefused, close_write_modules, messages, sessions
from ..store import ALLOWED_MODULE_COMPOSITIONS, Store

STANDING_STAND_DOWN_SEATS: frozenset[str] = frozenset({
    "role:inbox",
    "role:desk",
    "role:allocator",
})
VALID_DELETE_GUARD_MODES: frozenset[str] = frozenset({
    "enforce",
    "shadow",
    "off",
})
VALID_LIFECYCLE_DISPOSITIONS: frozenset[str] = frozenset({
    "settled",
    "kept",
})
_DISPOSITION_ENGINES: frozenset[str] = frozenset({
    "claude",
    "antigravity",
})
_TERMINAL_RESTART_RUN_STATES: frozenset[str] = frozenset({
    "completed",
    "refused",
    "not known",
})
_VALID_ARCHIVE_BASES: frozenset[str] = frozenset({
    "confirmed_delete",
    "operator_observed",
})
_HEX_LOWER: frozenset[str] = frozenset("0123456789abcdef")


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StateRefused("invalid_argument", f"{name} must be a non-empty string, got {value!r}")
    return value.strip()


def _require_finite_ts(now: float | None, name: str = "now") -> float:
    if now is None:
        return time.time()
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
        raise StateRefused("invalid_argument", f"{name} must be a finite number, got {now!r}")
    return float(now)


def _require_pos_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise StateRefused("invalid_argument", f"{name} must be a positive finite number, got {value!r}")
    num = float(value)
    if num <= 0.0:
        raise StateRefused("invalid_argument", f"{name} must be > 0, got {value!r}")
    return num


def _require_pos_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise StateRefused("invalid_argument", f"{name} must be an integer >= 1, got {value!r}")
    return value


def _require_nonneg_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise StateRefused("invalid_argument", f"{name} must be an integer >= 0, got {value!r}")
    return value


def _require_ap_id(value: Any, name: str = "program") -> str:
    try:
        return _ap_handle(value)
    except ValueError as err:
        raise StateRefused("invalid_argument", str(err)) from None


def _require_sha256_hex(value: Any, name: str = "archive_sha256") -> str:
    if not isinstance(value, str) or len(value) != 64 or any(ch not in _HEX_LOWER for ch in value):
        raise StateRefused(
            "invalid_argument",
            f"{name} must be a 64-character lowercase hexadecimal SHA-256 digest, got {value!r}",
        )
    return value


def _attest_primary_holder(tx: Any, caller: str | None, env: Mapping[str, Any] | None) -> str:
    """Keep unrelated program-wait, delete-guard, backup and archive acts primary-only."""
    row = sessions.check_caller(tx, caller, env)
    if not sessions.holds(tx, row["id"], "role:primary"):
        raise StateRefused("no_authority", f"caller {row['id']!r} does not hold role:primary")
    return str(row["id"])


# @beacon[
#   id=engine.operations.store@_attest_restart_caller,
#   slice_labels=opc-engine,opc-away,
#   kind=ast,
#   comment=Admit the primary holder or an active non-legacy Desk run only while holding strictly longer than one hour. Read Room.manager_away on the restart operation's own write transaction; preserve existing restart owners.,
# ]
def _attest_restart_caller(tx: Any, caller: str | None, env: Mapping[str, Any] | None, *, now: float) -> str:
    caller_row = sessions.check_caller(tx, caller, env)
    caller_id = str(caller_row["id"])
    if sessions.holds(tx, caller_id, "role:primary"):
        return caller_id
    if sessions.active_desk_run(tx, caller_row) is not None:
        away = Room.over(tx.store).manager_away(tx=tx)
        if not away["ok"]:
            raise StateRefused(str(away["code"]), str(away["message"]))
        current = away["data"]
        if current["mode"] == "holding" and current["away_since"] is not None and now > current["away_since"] + 3600:
            return caller_id
    raise StateRefused("no_authority", "restart requires the primary or an active Desk run while holding over one hour")


def _attest_desk_or_primary(tx: Any, caller: str | None, env: Mapping[str, Any] | None) -> str:
    caller_row = sessions.check_caller(tx, caller, env)
    caller_id = str(caller_row["id"])
    if (
        sessions.holds(tx, caller_id, "role:primary")
        or sessions.active_desk_run(tx, caller_row) is not None
    ):
        return caller_id
    raise StateRefused(
        "no_authority",
        f"caller {caller_id!r} holds neither role:primary nor an active open desk-run",
    )


def _attest_unit_with_act(env: Mapping[str, Any] | None, *, act: str) -> str:
    try:
        unit_kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise StateRefused(err.code, err.message) from None
    actor_row = actors.get(f"{bare_unit}.service")
    if actor_row is None or act not in actor_row["acts"]:
        raise StateRefused(
            "act_not_listed",
            f"{unit_kind}:{bare_unit} does not list act {act!r} in config/field_ownership.toml",
        )
    return f"{unit_kind}:{bare_unit}"


def _require_program_exists(store: Store, tx: Any, pid: str) -> dict[str, Any]:
    ans = Room.over(store).program(pid, tx=tx, live=False)
    if not ans["ok"]:
        code = "not_found" if ans["code"] in ("not_found", "no_program") else str(ans["code"])
        raise StateRefused(code, str(ans["message"]))
    return dict(ans["data"])


# ------------------------------------------------------------------ OpenCode restarts (§5.1 act 10)


# @beacon[
#   id=engine.operations.store@create_opencode_restart_request,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Idempotent restart request through _attest_restart_caller in one operations transaction: primary or active Desk run with the transaction-bound strict holding-over-one-hour premise.,
# ]
def create_opencode_restart_request(
    store: Store,
    *,
    request_id: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> tuple[dict[str, Any], bool]:
    """Create a waiting restart request through the shared restart-caller admission."""
    req_id = _require_non_empty_str(request_id, "request_id")
    ts = _require_finite_ts(now)
    with store.write("operations") as tx:
        caller_id = _attest_restart_caller(tx, caller, env, now=ts)
        existing = tx.execute(
            "SELECT * FROM opencode_restart_requests WHERE id = ?",
            (req_id,),
        ).fetchone()
        if existing is not None:
            return dict(existing), False
        row = tx.execute(
            """INSERT INTO opencode_restart_requests (
                id, requested_by, requested_at, admission_state,
                ready_at, stop_generation, run_id,
                cancelled_at, cancelled_by, cancel_reason
            ) VALUES (?, ?, ?, 'waiting', NULL, NULL, NULL, NULL, NULL, NULL)
            RETURNING *""",
            (req_id, caller_id, ts),
        ).fetchone()
        return dict(row), True


# @beacon[
#   id=engine.operations.store@cancel_opencode_restart_request,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Requester-or-primary CAS cancellation of a waiting/ready opencode_restart_requests row (refuses already_assigned, idempotent on cancelled).,
# ]
def cancel_opencode_restart_request(
    store: Store,
    *,
    request_id: str,
    reason: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Explicitly cancel a `'waiting'` or `'ready'` restart request as requester or `role:primary`."""
    req_id = _require_non_empty_str(request_id, "request_id")
    why = _require_non_empty_str(reason, "reason")
    ts = _require_finite_ts(now)
    with store.write("operations") as tx:
        caller_id = str(sessions.check_caller(tx, caller, env)["id"])
        row = tx.execute(
            "SELECT * FROM opencode_restart_requests WHERE id = ?",
            (req_id,),
        ).fetchone()
        if row is None:
            raise StateRefused("not_found", f"opencode restart request not found: {req_id!r}")
        if caller_id != row["requested_by"] and not sessions.holds(tx, caller_id, "role:primary"):
            raise StateRefused(
                "no_authority",
                f"caller {caller_id!r} is neither requester {row['requested_by']!r} nor role:primary",
            )
        state = row["admission_state"]
        if state == "assigned":
            raise StateRefused(
                "already_assigned",
                f"opencode restart request {req_id!r} is already assigned to run {row['run_id']!r}",
            )
        if state == "cancelled":
            return {**dict(row), "changed": False}
        updated = tx.execute(
            """UPDATE opencode_restart_requests
               SET admission_state = 'cancelled',
                   cancelled_at = ?,
                   cancelled_by = ?,
                   cancel_reason = ?
               WHERE id = ? AND admission_state IN ('waiting', 'ready')
               RETURNING *""",
            (ts, caller_id, why, req_id),
        ).fetchone()
        if updated is None:
            raise StateRefused("already_assigned", f"opencode restart request {req_id!r} changed concurrently")
        return {**dict(updated), "changed": True}


def cancel_unrunnable_waiting_restart_requests(
    store: Store,
    *,
    cancelled_by: str,
    preflight_gone: Mapping[str, int] | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Cancel on an act stop, Room-confirmed deletion or the recorded preflight-gone generation."""
    actor = _require_non_empty_str(cancelled_by, "cancelled_by")
    ts = _require_finite_ts(now)
    gone_map: dict[str, int] = {}
    if preflight_gone is not None:
        if not isinstance(preflight_gone, Mapping):
            raise StateRefused("invalid_argument", "preflight_gone must be a mapping or None")
        for sid, gen in preflight_gone.items():
            sid_s = _require_non_empty_str(sid, "preflight_gone key")
            gone_map[sid_s] = _require_pos_int(gen, f"preflight_gone[{sid_s!r}]")

    cancelled: list[dict[str, Any]] = []
    with store.write("operations") as tx:
        waiting_rows = tx.execute(
            "SELECT * FROM opencode_restart_requests INDEXED BY opencode_restart_requests_state_id "
            "WHERE admission_state = 'waiting' ORDER BY id ASC"
        ).fetchall()
        for row in waiting_rows:
            requester = row["requested_by"]
            srow = tx.execute(
                "SELECT engine, generation, live_state, stop_act_generation FROM sessions WHERE id = ?",
                (requester,),
            ).fetchone()
            if srow is None:
                continue
            cancel_reason: str | None = None
            if sessions.ended_by_act(srow):
                cancel_reason = "requester_closed"
            else:
                purge_ans = Room.over(store).purge(requester, tx=tx)
                if not purge_ans["ok"] and purge_ans["code"] != "not_found":
                    raise StateRefused(purge_ans["code"], purge_ans["message"])
                if purge_ans["ok"] and purge_ans["data"]["state"] == "purged":
                    cancel_reason = "requester_closed"
                elif (
                    requester in gone_map
                    and srow["engine"] in ("claude", "antigravity")
                    and srow["generation"] == gone_map[requester]
                ):
                    cancel_reason = "requester_gone"
            if cancel_reason is None:
                continue
            updated = tx.execute(
                """UPDATE opencode_restart_requests
                   SET admission_state = 'cancelled',
                       cancelled_at = ?,
                       cancelled_by = ?,
                       cancel_reason = ?
                   WHERE id = ? AND admission_state = 'waiting'
                   RETURNING *""",
                (ts, actor, cancel_reason, row["id"]),
            ).fetchone()
            if updated is not None:
                cancelled.append(dict(updated))
    return cancelled


def mark_interrupted_opencode_restart_runs(
    store: Store,
    *,
    current_run_id: str,
    current_boot_id: str,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Mark every earlier `'started'` restart run (`id != current_run_id`) as `'not known'` without re-executing."""
    cur_run = _require_non_empty_str(current_run_id, "current_run_id")
    cur_boot = _require_non_empty_str(current_boot_id, "current_boot_id")
    ts = _require_finite_ts(now)
    updated_runs: list[dict[str, Any]] = []
    with store.write("operations") as tx:
        started_rows = tx.execute(
            "SELECT * FROM opencode_restart_runs INDEXED BY opencode_restart_runs_state "
            "WHERE state = 'started' ORDER BY rowid ASC"
        ).fetchall()
        for row in started_rows:
            if row["id"] == cur_run:
                continue
            answer_json = json.dumps(
                {
                    "current_boot_id": cur_boot,
                    "original_boot_id": row["boot_id"],
                    "superseded_by_invocation": cur_run,
                },
                sort_keys=True,
            )
            upd = tx.execute(
                """UPDATE opencode_restart_runs
                   SET state = 'not known', finished_at = ?, answer_json = ?
                   WHERE id = ? AND state = 'started'
                   RETURNING *""",
                (ts, answer_json, row["id"]),
            ).fetchone()
            if upd is not None:
                updated_runs.append(dict(upd))
    return updated_runs


# @beacon[
#   id=engine.operations.store@recover_opencode_restart_run,
#   slice_labels=opc-engine,opc-away,
#   kind=ast,
#   comment=Recover only an ended started restart run as not known, through _attest_restart_caller in the same operations transaction. Primary admission remains; the active Desk exception reads strict holding-over-one-hour facts on that transaction. Never infer completion from invocation.,
# ]
def recover_opencode_restart_run(
    store: Store,
    *,
    run_id: str,
    current_boot_id: str,
    active_invocation_id: str | None = None,
    native_result: Mapping[str, Any] | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Admitted restart recovery records an ended started run as not known, never completed."""
    rid = _require_non_empty_str(run_id, "run_id")
    cur_boot = _require_non_empty_str(current_boot_id, "current_boot_id")
    active_inv: str | None = None
    if active_invocation_id is not None:
        active_inv = _require_non_empty_str(active_invocation_id, "active_invocation_id")
    if native_result is not None and not isinstance(native_result, Mapping):
        raise StateRefused("invalid_argument", "native_result must be a mapping or None")
    ts = _require_finite_ts(now)

    with store.write("operations") as tx:
        caller_id = _attest_restart_caller(tx, caller, env, now=ts)
        if active_inv is not None and active_inv == rid:
            raise StateRefused(
                "run_still_active",
                f"opencode restart run {rid!r} matches the currently active invocation",
            )
        row = tx.execute(
            "SELECT * FROM opencode_restart_runs WHERE id = ?",
            (rid,),
        ).fetchone()
        if row is None:
            raise StateRefused("not_found", f"opencode restart run not found: {rid!r}")
        if row["state"] != "started":
            raise StateRefused(
                "invalid_state",
                f"opencode restart run {rid!r} is in state {row['state']!r}, expected 'started'",
            )
        payload = {
            "current_boot_id": cur_boot,
            "native_history": "available" if native_result is not None else "unavailable",
            "native_result": dict(native_result) if native_result is not None else None,
            "original_boot_id": row["boot_id"],
            "recovered_by": caller_id,
        }
        answer_json = json.dumps(payload, sort_keys=True)
        upd = tx.execute(
            """UPDATE opencode_restart_runs
               SET state = 'not known', finished_at = ?, answer_json = ?
               WHERE id = ? AND state = 'started'
               RETURNING *""",
            (ts, answer_json, rid),
        ).fetchone()
        if upd is None:
            raise StateRefused("invalid_state", f"opencode restart run {rid!r} changed concurrently")
        return dict(upd)


# @beacon[
#   id=engine.operations.store@claim_ready_opencode_restart_cohort,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Atomically claims the complete visible 'ready' restart cohort into one new 'started' opencode_restart_runs row in one short Store.write('operations') tx so restart I/O runs outside SQLite.,
# ]
def claim_ready_opencode_restart_cohort(
    store: Store,
    *,
    run_id: str,
    boot_id: str,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Atomically claim every currently `'ready'` restart request into one new `'started'` run, or return None."""
    rid = _require_non_empty_str(run_id, "run_id")
    bid = _require_non_empty_str(boot_id, "boot_id")
    ts = _require_finite_ts(now)
    with store.write("operations") as tx:
        ready_rows = tx.execute(
            "SELECT id FROM opencode_restart_requests INDEXED BY opencode_restart_requests_state_id "
            "WHERE admission_state = 'ready' ORDER BY id ASC"
        ).fetchall()
        if not ready_rows:
            return None
        ids = [str(r["id"]) for r in ready_rows]
        try:
            run_row = tx.execute(
                """INSERT INTO opencode_restart_runs (
                    id, boot_id, state, started_at, finished_at, answer_json
                ) VALUES (?, ?, 'started', ?, NULL, NULL)
                RETURNING *""",
                (rid, bid, ts),
            ).fetchone()
        except sqlite3.IntegrityError:
            raise StateRefused("already_exists", f"opencode restart run {rid!r} already exists") from None
        for offset in range(0, len(ids), 500):
            chunk = ids[offset : offset + 500]
            marks = ", ".join("?" for _ in chunk)
            tx.execute(
                f"UPDATE opencode_restart_requests "
                f"SET admission_state = 'assigned', run_id = ? "
                f"WHERE admission_state = 'ready' AND id IN ({marks})",
                (rid, *chunk),
            )
        return {"run": dict(run_row), "request_ids": ids}


def finish_opencode_restart_run(
    store: Store,
    *,
    run_id: str,
    state: str,
    answer: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record the terminal outcome (`completed`, `refused`, or `not known`) of a `'started'` restart run."""
    rid = _require_non_empty_str(run_id, "run_id")
    if not isinstance(state, str) or state not in _TERMINAL_RESTART_RUN_STATES:
        raise StateRefused(
            "invalid_argument",
            f"state must be one of {sorted(_TERMINAL_RESTART_RUN_STATES)}, got {state!r}",
        )
    if answer is not None and not isinstance(answer, Mapping):
        raise StateRefused("invalid_argument", "answer must be a mapping or None")
    ts = _require_finite_ts(now)
    answer_json = json.dumps(dict(answer), sort_keys=True) if answer is not None else None
    with store.write("operations") as tx:
        existing = tx.execute(
            "SELECT state FROM opencode_restart_runs WHERE id = ?",
            (rid,),
        ).fetchone()
        if existing is None:
            raise StateRefused("not_found", f"opencode restart run not found: {rid!r}")
        if existing["state"] != "started":
            raise StateRefused(
                "invalid_state",
                f"opencode restart run {rid!r} is in state {existing['state']!r}, expected 'started'",
            )
        upd = tx.execute(
            """UPDATE opencode_restart_runs
               SET state = ?, finished_at = ?, answer_json = ?
               WHERE id = ? AND state = 'started'
               RETURNING *""",
            (state, ts, answer_json, rid),
        ).fetchone()
        if upd is None:
            raise StateRefused("invalid_state", f"opencode restart run {rid!r} changed concurrently")
        return dict(upd)


# ------------------------------------------------------------------ Standing stand-downs (N-1)


def record_standing_stand_down(
    tx: Any,
    *,
    seat: str,
    seat_number: int,
    stood_down_by: str,
    now: float | None = None,
) -> dict[str, Any]:
    """In-transaction upsert of one `standing_stand_downs` row scoped to `seat_number`."""
    if not isinstance(seat, str) or seat not in STANDING_STAND_DOWN_SEATS:
        raise StateRefused(
            "invalid_argument",
            f"seat must be one of {sorted(STANDING_STAND_DOWN_SEATS)}, got {seat!r}",
        )
    snum = _require_pos_int(seat_number, "seat_number")
    by = _require_non_empty_str(stood_down_by, "stood_down_by")
    ts = _require_finite_ts(now)
    row = tx.execute(
        """INSERT INTO standing_stand_downs (seat, seat_number, stood_down_at, stood_down_by)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(seat) DO UPDATE SET
               seat_number = excluded.seat_number,
               stood_down_at = excluded.stood_down_at,
               stood_down_by = excluded.stood_down_by
           RETURNING *""",
        (seat, snum, ts, by),
    ).fetchone()
    return dict(row)


def stand_down_write_modules() -> tuple[str, ...]:
    """Canonical sorted Store.write module tuple unioning `close_write_modules()` with `'operations'`."""
    from ..state import park_write_modules

    close_mods = park_write_modules()
    mods = {close_mods} if isinstance(close_mods, str) else set(close_mods)
    comp = tuple(sorted(mods | {"operations", "state"}))
    if comp not in ALLOWED_MODULE_COMPOSITIONS:
        raise StateRefused(
            "invalid_store_composition",
            f"stand_down_write_modules resolved unadmitted Store.write composition {comp!r}",
        )
    return comp


# @beacon[
#   id=engine.operations.store@stand_down_standing_seat,
#   slice_labels=opc-engine,opc-data-map,opc-seat-lifecycle,
#   kind=ast,
#   comment=Atomic standing stand-down keeps primary-or-holder authority and the expect-seat CAS, records an act stop through Core X22 and the existing stand-down row for the exact seat_number, and leaves tenure in place. Its composition is the stop-act modules plus operations; seat mail holds while direct mail can wake the holder.,
# ]
def stand_down_standing_seat(
    store: Store,
    *,
    seat: str,
    expected_holder: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Close the expected holder of a standing seat and record its `seat_number`-scoped stand-down atomically."""
    if not isinstance(seat, str) or seat not in STANDING_STAND_DOWN_SEATS:
        raise StateRefused(
            "invalid_argument",
            f"seat must be one of {sorted(STANDING_STAND_DOWN_SEATS)}, got {seat!r}",
        )
    holder_id = _require_non_empty_str(expected_holder, "expected_holder")
    ts = _require_finite_ts(now)
    with store.write(stand_down_write_modules()) as tx:
        caller_id = str(sessions.check_caller(tx, caller, env)["id"])
        if not (sessions.holds(tx, caller_id, "role:primary") or sessions.holds(tx, caller_id, seat)):
            raise StateRefused(
                "no_authority",
                f"caller {caller_id!r} holds neither role:primary nor {seat!r}",
            )
        target = tx.execute(
            "SELECT seat, holds_seat, seat_number FROM sessions WHERE id = ?",
            (holder_id,),
        ).fetchone()
        if target is None:
            raise StateRefused("no_session_row", f"session {holder_id!r} has no row")
        if target["seat"] != seat or target["holds_seat"] != 1:
            raise StateRefused("holder_changed", f"session {holder_id!r} no longer holds {seat!r}")
        if target["seat_number"] is None:
            raise StateRefused(
                "seat_number_not_recorded",
                f"session {holder_id!r} has no recorded seat_number for {seat!r}",
            )
        snum = int(target["seat_number"])
        close_res = sessions.mark_stopped(
            tx,
            session=holder_id,
            cause="act",
            by=caller,
            env=env,
            expect_seat=seat,
            entry_point="operations.stand_down_standing_seat",
            now=ts,
        )
        sd_row = record_standing_stand_down(
            tx,
            seat=seat,
            seat_number=snum,
            stood_down_by=caller_id,
            now=ts,
        )
        return {
            "seat": seat,
            "holder": holder_id,
            "seat_number": snum,
            "close": close_res,
            "stand_down": sd_row,
        }


# ------------------------------------------------------------------ Dan waits on (N-2)


# @beacon[
#   id=engine.operations.store@set_program_wait,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Primary-only writer upserting one operations.program_waits row after verifying program existence through Room.,
# ]
def set_program_wait(
    store: Store,
    *,
    program: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Declare that Dan waits on `program` (`role:primary` only)."""
    pid = _require_ap_id(program)
    ts = _require_finite_ts(now)
    with store.write("operations") as tx:
        caller_id = _attest_primary_holder(tx, caller, env)
        _require_program_exists(store, tx, pid)
        row = tx.execute(
            """INSERT INTO program_waits (program, waited_on_at, waited_on_by)
               VALUES (?, ?, ?)
               ON CONFLICT(program) DO UPDATE SET
                   waited_on_at = excluded.waited_on_at,
                   waited_on_by = excluded.waited_on_by
               RETURNING *""",
            (pid, ts, caller_id),
        ).fetchone()
        return dict(row)


def clear_program_wait(
    store: Store,
    *,
    program: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Clear `program_waits` for `program` (`role:primary` only)."""
    pid = _require_ap_id(program)
    if now is not None:
        _require_finite_ts(now)
    with store.write("operations") as tx:
        _attest_primary_holder(tx, caller, env)
        cur = tx.execute("DELETE FROM program_waits WHERE program = ?", (pid,))
        return {"program": pid, "cleared": cur.rowcount > 0}


# ------------------------------------------------------------------ Delete guard mode (N-3)


# @beacon[
#   id=engine.operations.store@set_delete_guard_mode,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Primary-only version-CAS writer for singleton operations.delete_guard_mode(id=1): initializes version 1 on expected_version=0 or increments on exact version match, refusing version_conflict on drift.,
# ]
def set_delete_guard_mode(
    store: Store,
    *,
    mode: str,
    expected_version: int,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Update singleton `delete_guard_mode` via compare-and-set on `version` (`role:primary` only)."""
    if not isinstance(mode, str) or mode not in VALID_DELETE_GUARD_MODES:
        raise StateRefused(
            "invalid_argument",
            f"mode must be one of {sorted(VALID_DELETE_GUARD_MODES)}, got {mode!r}",
        )
    exp = _require_nonneg_int(expected_version, "expected_version")
    ts = _require_finite_ts(now)
    with store.write("operations") as tx:
        caller_id = _attest_primary_holder(tx, caller, env)
        if exp == 0:
            existing = tx.execute("SELECT version FROM delete_guard_mode WHERE id = 1").fetchone()
            if existing is not None:
                raise StateRefused(
                    "version_conflict",
                    f"delete_guard_mode already initialized at version {existing['version']}, expected 0",
                )
            new_version = 1
            tx.execute(
                """INSERT INTO delete_guard_mode (id, mode, version, set_at, set_by)
                   VALUES (1, ?, 1, ?, ?)""",
                (mode, ts, caller_id),
            )
        else:
            new_version = exp + 1
            cur = tx.execute(
                """UPDATE delete_guard_mode
                   SET mode = ?, version = ?, set_at = ?, set_by = ?
                   WHERE id = 1 AND version = ?""",
                (mode, new_version, ts, caller_id, exp),
            )
            if cur.rowcount != 1:
                existing = tx.execute("SELECT version FROM delete_guard_mode WHERE id = 1").fetchone()
                actual = "absent" if existing is None else str(existing["version"])
                raise StateRefused(
                    "version_conflict",
                    f"delete_guard_mode version conflict: expected {exp}, actual {actual}",
                )
        return {
            "mode": mode,
            "version": new_version,
            "set_at": ts,
            "set_by": caller_id,
        }


# ------------------------------------------------------------------ Backup deadlines (N-10)


# @beacon[
#   id=engine.operations.store@issue_first_backup_deadline,
#   slice_labels=opc-engine,opc-data-map,opc-mail,
#   kind=ast,
#   comment=Primary-only initial N-10 backup-deadline issuer in one ('operations', 'state') tx: refuses already_exists if head exists, inserts backup-due:<key>:1 ring via messages.send_message, and writes backup_deadlines head pointer.,
# ]
def issue_first_backup_deadline(
    store: Store,
    *,
    key: str,
    due_s: int | float,
    body: str | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Issue the first `backup-due:<key>:1` ring and `backup_deadlines` pointer (`role:primary` only)."""
    bkey = _require_non_empty_str(key, "key")
    due = _require_pos_finite(due_s, "due_s")
    ts = _require_finite_ts(now)
    explicit_body = _require_non_empty_str(body, "body") if body is not None else None
    with store.write(("operations", "state")) as tx:
        caller_id = _attest_primary_holder(tx, caller, env)
        existing = tx.execute(
            "SELECT n, message_id FROM backup_deadlines WHERE key = ?",
            (bkey,),
        ).fetchone()
        if existing is not None:
            raise StateRefused(
                "already_exists",
                f"backup deadline for key {bkey!r} already exists at n={existing['n']}",
            )
        due_at = ts + due
        if explicit_body is not None:
            eff_body = explicit_body
        else:
            ts_iso = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            due_iso = datetime.fromtimestamp(due_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            eff_body = (
                f"no renewal of the {bkey} backup deadline recorded since {ts_iso} "
                f"(initial ring issued by {caller_id}); it fell due at {due_iso}; "
                f"the vault's own receipts, shown by `oc.sh backup status`, record what succeeded."
            )
        msg, _created = messages.send_message(
            tx,
            kind="ring",
            key=f"backup-due:{bkey}:1",
            to="role:primary",
            delivery="steer",
            wake=f"at:{due_at}",
            body=eff_body,
            sender=caller_id,
            env=env,
            now=ts,
        )
        mid = int(msg["id"])
        tx.execute(
            "INSERT INTO backup_deadlines (key, n, message_id) VALUES (?, 1, ?)",
            (bkey, mid),
        )
        return {"key": bkey, "n": 1, "message_id": mid, "message": msg}


# @beacon[
#   id=engine.operations.store@renew_backup_deadline,
#   slice_labels=opc-engine,opc-data-map,opc-mail,
#   kind=ast,
#   comment=Attested-job N-10 backup-deadline renewal in one ('operations', 'state') tx (called strictly after durable receipt fsync outside SQLite): increments head n, supersedes prior message_id via messages.send_message with caller-supplied explicit act, and updates backup_deadlines.,
# ]
def renew_backup_deadline(
    store: Store,
    *,
    key: str,
    due_s: int | float,
    body: str,
    act: str,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Renew one backup key's `backup-due:<key>:<n>` ring as an attested unit after durable receipt."""
    bkey = _require_non_empty_str(key, "key")
    due = _require_pos_finite(due_s, "due_s")
    eff_body = _require_non_empty_str(body, "body")
    eff_act = _require_non_empty_str(act, "act")
    ts = _require_finite_ts(now)
    with store.write(("operations", "state")) as tx:
        head = tx.execute(
            "SELECT n, message_id FROM backup_deadlines WHERE key = ?",
            (bkey,),
        ).fetchone()
        next_n = 1 if head is None else int(head["n"]) + 1
        prev_mid = None if head is None else int(head["message_id"])
        msg, _created = messages.send_message(
            tx,
            kind="ring",
            key=f"backup-due:{bkey}:{next_n}",
            to="role:primary",
            delivery="steer",
            wake=f"at:{ts + due}",
            body=eff_body,
            supersedes=prev_mid,
            attested_actor=True,
            act=eff_act,
            env=env,
            now=ts,
        )
        mid = int(msg["id"])
        tx.execute(
            """INSERT INTO backup_deadlines (key, n, message_id)
               VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET
                   n = excluded.n,
                   message_id = excluded.message_id""",
            (bkey, next_n, mid),
        )
        return {
            "key": bkey,
            "n": next_n,
            "message_id": mid,
            "supersedes": prev_mid,
            "message": msg,
        }


# ------------------------------------------------------------------ Archive facts (§11.5)


# @beacon[
#   id=engine.operations.store@set_archive_target,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Records a program's earlier-record Dock handle in operations.archive_targets for a caller holding program:<P> or role:primary (or a kernel-attested non-session unit with the declared act) after verifying program existence through Room.,
# ]
def set_archive_target(
    store: Store,
    *,
    program: str,
    dock: str,
    caller: str | None = None,
    attested_actor: bool = False,
    act: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record or update `archive_targets` for `program` (`program:<P>` holder, `role:primary`, or attested unit)."""
    pid = _require_ap_id(program)
    dock_val = _require_non_empty_str(dock, "dock")
    if not isinstance(attested_actor, bool):
        raise StateRefused("invalid_argument", f"attested_actor must be bool, got {attested_actor!r}")
    ts = _require_finite_ts(now)
    with store.write("operations") as tx:
        if attested_actor:
            eff_act = _require_non_empty_str(act, "act")
            caller_id = _attest_unit_with_act(env, act=eff_act)
        else:
            caller_id = str(sessions.check_caller(tx, caller, env)["id"])
            if not (
                sessions.holds(tx, caller_id, f"program:{pid}")
                or sessions.holds(tx, caller_id, "role:primary")
            ):
                raise StateRefused(
                    "no_authority",
                    f"caller {caller_id!r} holds neither program:{pid} nor role:primary",
                )
        _require_program_exists(store, tx, pid)
        row = tx.execute(
            """INSERT INTO archive_targets (program, dock, set_by, set_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(program) DO UPDATE SET
                   dock = excluded.dock,
                   set_by = excluded.set_by,
                   set_at = excluded.set_at
               RETURNING *""",
            (pid, dock_val, caller_id, ts),
        ).fetchone()
        return dict(row)


# @beacon[
#   id=engine.operations.store@record_program_archive,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=Single-owner writer for operations.program_archives (Unit 7 sole archival caller, §11:88): refuses open programs (lifecycle != sealed or any open session), attests role:primary or kernel-attested unit (confirmed_delete only), idempotent on exact repeat, refuses already_archived on conflict, short tx only.,
# ]
def record_program_archive(
    store: Store,
    *,
    program: str,
    archive_path: str,
    archive_sha256: str,
    basis: str,
    caller: str | None = None,
    attested_actor: bool = False,
    act: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record a verified whole-program archive fact in `program_archives` (refusing any open program)."""
    pid = _require_ap_id(program)
    apath = _require_non_empty_str(archive_path, "archive_path")
    asha = _require_sha256_hex(archive_sha256, "archive_sha256")
    if not isinstance(basis, str) or basis not in _VALID_ARCHIVE_BASES:
        raise StateRefused(
            "invalid_argument",
            f"basis must be one of {sorted(_VALID_ARCHIVE_BASES)}, got {basis!r}",
        )
    if not isinstance(attested_actor, bool):
        raise StateRefused("invalid_argument", f"attested_actor must be bool, got {attested_actor!r}")
    ts = _require_finite_ts(now)

    with store.write("operations") as tx:
        if attested_actor:
            if basis != "confirmed_delete":
                raise StateRefused(
                    "no_authority",
                    f"attested_actor may record only basis='confirmed_delete', got {basis!r}",
                )
            eff_act = _require_non_empty_str(act, "act")
            actor_id = _attest_unit_with_act(env, act=eff_act)
        else:
            actor_id = _attest_primary_holder(tx, caller, env)

        prog_data = _require_program_exists(store, tx, pid)
        if prog_data.get("lifecycle") != "sealed":
            raise StateRefused(
                "program_still_open",
                f"program {pid} lifecycle is {prog_data.get('lifecycle')!r}, must be 'sealed'",
            )
        open_ans = Room.over(store).running_sessions(program=pid, live=False, tx=tx)
        if not open_ans["ok"]:
            raise StateRefused(str(open_ans["code"]), str(open_ans["message"]))
        if open_ans.get("items"):
            raise StateRefused(
                "program_still_open",
                f"program {pid} still has {len(open_ans['items'])} open session(s)",
            )

        existing = tx.execute(
            "SELECT * FROM program_archives WHERE program = ?",
            (pid,),
        ).fetchone()
        if existing is not None:
            if (
                existing["archive_path"] == apath
                and existing["archive_sha256"] == asha
                and existing["basis"] == basis
            ):
                return {**dict(existing), "changed": False}
            raise StateRefused(
                "already_archived",
                f"program {pid} already has a conflicting archive record",
            )

        row = tx.execute(
            """INSERT INTO program_archives (
                program, archive_path, archive_sha256, observed_by, observed_at, basis
            ) VALUES (?, ?, ?, ?, ?, ?)
            RETURNING *""",
            (pid, apath, asha, actor_id, ts, basis),
        ).fetchone()
        return {**dict(row), "changed": True}


# ------------------------------------------------------------------ Halt recovery helper (X-13)


# @beacon[
#   id=engine.operations.store@record_halt_recovery_session,
#   slice_labels=opc-engine,opc-data-map,opc-seat-lifecycle,
#   kind=ast,
#   comment=In-transaction idempotent INSERT OR IGNORE writer for operations.halt_recovery_sessions(incident_id, session_id, granted_by, granted_at) invoked by F8 X1(phase='record').,
# ]
def record_halt_recovery_session(
    tx: Any,
    *,
    incident_id: str,
    session_id: str,
    granted_by: str,
    now: float | None = None,
) -> dict[str, Any]:
    """In-transaction idempotent registration of `(incident_id, session_id)` in `halt_recovery_sessions`."""
    iid = _require_non_empty_str(incident_id, "incident_id")
    sid = _require_non_empty_str(session_id, "session_id")
    by = _require_non_empty_str(granted_by, "granted_by")
    ts = _require_finite_ts(now)
    tx.execute(
        """INSERT OR IGNORE INTO halt_recovery_sessions (
            incident_id, session_id, granted_by, granted_at
        ) VALUES (?, ?, ?, ?)""",
        (iid, sid, by, ts),
    )
    row = tx.execute(
        "SELECT incident_id, session_id, granted_by, granted_at "
        "FROM halt_recovery_sessions WHERE incident_id = ? AND session_id = ?",
        (iid, sid),
    ).fetchone()
    return dict(row)


# ------------------------------------------------------------------ Lifecycle dispositions (rev 7 [ap:PA86LX])


# @beacon[
#   id=engine.operations.store@record_lifecycle_disposition,
#   slice_labels=opc-engine,opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole writer for operations.lifecycle_dispositions inside Store.write('operations'): attests role:primary or an active open non-legacy desk-run, enforces Claude/Neon positive generation, purge absence, optional generation CAS, and live_state=='stopped' for 'settled' (never touching sessions.drained_generation or live_state), and upserts (session, generation, disposition, reason, decided_by, decided_at).,
# ]
def record_lifecycle_disposition(
    store: Store,
    *,
    session: str,
    disposition: str,
    reason: str,
    expected_generation: int | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record a `'settled'` or `'kept'` disposition for one Claude/Neon session generation in `operations`."""
    sid = _require_non_empty_str(session, "session")
    if not isinstance(disposition, str) or disposition not in VALID_LIFECYCLE_DISPOSITIONS:
        raise StateRefused(
            "invalid_argument",
            f"disposition must be one of {sorted(VALID_LIFECYCLE_DISPOSITIONS)}, got {disposition!r}",
        )
    why = _require_non_empty_str(reason, "reason")
    exp_gen = (
        _require_pos_int(expected_generation, "expected_generation")
        if expected_generation is not None
        else None
    )
    ts = _require_finite_ts(now)

    with store.write("operations") as tx:
        caller_id = _attest_desk_or_primary(tx, caller, env)
        if disposition == "settled" and sid == caller_id:
            raise StateRefused(
                "cannot_settle_self",
                f"caller {caller_id!r} cannot settle its own session",
            )
        ans = Room.over(store).session(sid, tx=tx, live=False)
        if not ans["ok"]:
            code = "no_session_row" if ans["code"] in ("not_found", "no_session_row") else str(ans["code"])
            raise StateRefused(code, str(ans["message"]))
        srow = ans["data"]
        engine = str(srow["engine"])
        if engine not in _DISPOSITION_ENGINES:
            raise StateRefused(
                "invalid_argument",
                f"session {sid!r} has engine {engine!r}; lifecycle dispositions apply only to "
                f"Claude and Neon sessions (use `oc.sh seat close {sid}` for OpenCode)",
            )
        gen = srow.get("generation")
        if type(gen) is not int or gen < 1:
            raise StateRefused(
                "generation_not_recorded",
                f"session {sid!r} has no recorded positive generation (got {gen!r})",
            )
        if exp_gen is not None and gen != exp_gen:
            raise StateRefused(
                "stale_generation",
                f"session {sid!r} is on generation {gen}, expected {exp_gen}",
            )
        if srow.get("purge_state") == "purged":
            raise StateRefused("session_deleted", f"session {sid!r} is already purged")

        if disposition == "settled":
            if srow.get("live_state") != "stopped":
                raise StateRefused(
                    "session_not_stopped",
                    f"session {sid!r} is {srow.get('live_state')!r}, not 'stopped'; "
                    f"run `oc.sh seat close {sid}` first",
                )
            drained_gen = srow.get("drained_generation")
            if isinstance(drained_gen, int) and not isinstance(drained_gen, bool) and drained_gen >= gen:
                return {
                    "session": sid,
                    "engine": engine,
                    "generation": gen,
                    "disposition": "settled",
                    "status": "already_settled",
                    "changed": False,
                    "reason": why,
                    "decided_by": caller_id,
                    "decided_at": ts,
                }
            existing = tx.execute(
                "SELECT session, generation, disposition, reason, decided_by, decided_at "
                "FROM lifecycle_dispositions WHERE session = ?",
                (sid,),
            ).fetchone()
            if (
                existing is not None
                and int(existing["generation"]) == gen
                and existing["disposition"] == "settled"
            ):
                return {
                    "session": sid,
                    "engine": engine,
                    "generation": gen,
                    "disposition": "settled",
                    "status": "already_settled",
                    "changed": False,
                    "reason": existing["reason"],
                    "decided_by": existing["decided_by"],
                    "decided_at": existing["decided_at"],
                }

        saved = tx.execute(
            """INSERT INTO lifecycle_dispositions (
                session, generation, disposition, reason, decided_by, decided_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(session) DO UPDATE SET
                generation = excluded.generation,
                disposition = excluded.disposition,
                reason = excluded.reason,
                decided_by = excluded.decided_by,
                decided_at = excluded.decided_at
            RETURNING session, generation, disposition, reason, decided_by, decided_at""",
            (sid, gen, disposition, why, caller_id, ts),
        ).fetchone()
        return {
            **dict(saved),
            "engine": engine,
            "status": disposition,
            "changed": True,
        }


# @beacon[
#   id=engine.operations.store@clear_lifecycle_disposition,
#   slice_labels=opc-engine,opc-data-map,opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole clearer for operations.lifecycle_dispositions inside Store.write('operations'): attests role:primary or an active open non-legacy desk-run, enforces optional generation CAS, and deletes the session's disposition row.,
# ]
def clear_lifecycle_disposition(
    store: Store,
    *,
    session: str,
    expected_generation: int | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Clear any recorded `lifecycle_dispositions` row for `session` as Desk or Manager."""
    sid = _require_non_empty_str(session, "session")
    exp_gen = (
        _require_pos_int(expected_generation, "expected_generation")
        if expected_generation is not None
        else None
    )
    if now is not None:
        _require_finite_ts(now)
    with store.write("operations") as tx:
        _attest_desk_or_primary(tx, caller, env)
        if exp_gen is not None:
            ans = Room.over(store).session(sid, tx=tx, live=False)
            if not ans["ok"]:
                code = "no_session_row" if ans["code"] in ("not_found", "no_session_row") else str(ans["code"])
                raise StateRefused(code, str(ans["message"]))
            actual_gen = ans["data"].get("generation")
            if actual_gen != exp_gen:
                raise StateRefused(
                    "stale_generation",
                    f"session {sid!r} is on generation {actual_gen!r}, expected {exp_gen}",
                )
        cur = tx.execute("DELETE FROM lifecycle_dispositions WHERE session = ?", (sid,))
        cleared = cur.rowcount > 0
        return {
            "session": sid,
            "status": "cleared" if cleared else "not_held",
            "cleared": cleared,
        }
