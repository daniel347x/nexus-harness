#!/usr/bin/env python3
"""oc.sh lifecycle — reconcile engine facts, apply role inactivity rules, and handle unknown sessions."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any, Mapping, TextIO

from claude_headless import census
from engine import identity
from engine.identity import IdentityRefused
from engine.msg.store import Mail
from engine.operations import (
    clear_lifecycle_disposition,
    record_lifecycle_disposition,
    schema as operations_schema,
)
from engine.room import _ENGINES, Room, _read_claude_turn
from engine.state import StateRefused, close_write_modules, process as process_state, sessions
from engine.state.process import read_process
from engine.store import Store, StoreError, default_path
import oc_backend
import oc_client
import oc_common
import seat_roles

ACTOR = "job:oc-lifecycle"
HOST_ENGINES = ("claude", "antigravity")
STANDING_SEATS = ("role:inbox", "role:desk", "role:allocator")


# @beacon[
#   id=oc-lifecycle@_limits,
#   slice_labels=opc-session-lifecycle,opc-optimizer-clock,
#   kind=ast,
#   comment=Read and validate [lifecycle.idle_s] and [lifecycle.idle_s_engine] fail-closed from config/seat_roles.toml (required TOML tables, finite positive non-bool numbers, engine keys checked against engine.room._ENGINES, zero code default or 3600 s floor).,
# ]
def _limits() -> tuple[dict[str, float], dict[str, float]]:
    """Read fail-closed per-role and per-engine idle limits from config/seat_roles.toml."""
    def _positive_number(value: Any, label: str) -> float:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not value > 0
        ):
            raise seat_roles.InvalidSeatRolesConfig(
                f"{label} must be a positive finite number, not {value!r}."
            )
        return float(value)

    document = seat_roles.load_seat_roles()
    lifecycle = document.get("lifecycle")
    if not isinstance(lifecycle, dict):
        raise seat_roles.InvalidSeatRolesConfig("[lifecycle] is required.")
    values = lifecycle.get("idle_s")
    required = set(document["roles"]["all"]) | {"seat", "conductor_fork"}
    if not isinstance(values, dict):
        raise seat_roles.InvalidSeatRolesConfig("[lifecycle.idle_s] is required.")
    role_limits = {
        role: _positive_number(values.get(role), f"[lifecycle.idle_s].{role}")
        for role in required | set(values)
    }
    engine_values = lifecycle.get("idle_s_engine")
    if not isinstance(engine_values, dict):
        raise seat_roles.InvalidSeatRolesConfig("[lifecycle.idle_s_engine] is required.")
    known_engines = set(_ENGINES)
    engine_limits: dict[str, float] = {}
    for engine, value in engine_values.items():
        if engine not in known_engines:
            raise seat_roles.InvalidSeatRolesConfig(
                f"[lifecycle.idle_s_engine].{engine} is not a declared engine ({', '.join(_ENGINES)})."
            )
        engine_limits[engine] = _positive_number(value, f"[lifecycle.idle_s_engine].{engine}")
    return role_limits, engine_limits


def _require_actor(env: Mapping[str, Any] | None) -> None:
    try:
        unit = identity.attested_unit(environ=env)
        row = identity.load_non_session_actors().get("oc-lifecycle.service")
    except IdentityRefused as exc:
        raise StateRefused(exc.code, exc.message) from None
    if tuple(unit) != ("job", "oc-lifecycle"):
        raise StateRefused("no_authority", "The lifecycle pass requires job:oc-lifecycle.")
    required = {"lifecycle_reconcile", "lifecycle_stop", "seat_cutoff_replace", "desk_escalate"}
    if row is None or not required <= set(row["acts"]):
        raise StateRefused("act_not_listed", "The lifecycle unit must list its four declared acts.")


def _items(answer: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not answer.get("ok"):
        raise StateRefused("store_read_error", str(answer.get("error")))
    return answer["items"]


def _data(answer: Mapping[str, Any]) -> dict[str, Any]:
    if not answer.get("ok"):
        raise StateRefused("store_read_error", str(answer.get("error")))
    return answer["data"]


def _recent_activity(message: Mapping[str, Any]) -> float | None:
    """Read the native message's millisecond times, not a transcript or receipt clock."""
    stamps = message.get("info", message).get("time", {})
    values = [
        value / 1000 for field in ("created", "completed")
        if isinstance(value := stamps.get(field), (int, float))
        and not isinstance(value, bool) and math.isfinite(value)
    ]
    return max(values) if values else None


# @beacon[
#   id=oc-lifecycle@run_pass,
#   slice_labels=opc-session-lifecycle,opc-optimizer-clock,opc-claude-host-sessions,opc-neon-host,
#   kind=ast,
#   comment=The one five-minute lifecycle look for all three engines: validate role and per-engine idle configuration and actor, read active Room.lifecycle_dispositions once, always probe read_process and reconcile running plus act-stopped undrained host rows (suppressing only process_not_known escalation for active settled/kept dispositions), reconcile OpenCode via UP-04 GET /api/session/active (active stopped -> mark_running reconcile preserving stop_act_generation; running ended_by_act absent from active -> re-verify inside Store.write('state') and settle via mark_stopped cause='gone' for execution absence only, while unreachable/error stays not known with zero settlement), then apply Rule A stuck-holder replacement, Rule B desk-run cutoff and Rule C inactivity through oc_seat.stop_session with per-row isolation and Desk escalation.,
# ]
def run_pass(
    store: Store, *, env: Mapping[str, Any] | None = None,
    host: Any = None, now: float | None = None,
) -> dict[str, Any]:
    """Correct the recorded state, then stop only under the locked ordered rules with each rule's declared provenance."""
    import oc_seat
    import oc_standing

    role_limits, engine_limits = _limits()
    cutoff = seat_roles.seat_cutoff_seconds()
    _require_actor(env)
    ts = time.time() if now is None else float(now)
    room = Room(store, clock=lambda: ts)
    dispositions: dict[str, dict[str, Any]] = {}
    cursor: str | None = None
    while True:
        disp_ans = room.lifecycle_dispositions(active_only=True, limit=200, cursor=cursor)
        for item in _items(disp_ans):
            dispositions[item["session"]] = item
        if not disp_ans.get("has_more"):
            break
        cursor = disp_ans.get("next_cursor")

    ledger: dict[str, Any] = {
        "code": 0,
        "reconciled": [],
        "stopped": [],
        "replaced": [],
        "desk": [],
        "suppressed": [],
        "kept": [],
    }

    def escalate(
        row: Mapping[str, Any],
        reason: str,
        detail: Any = None,
        *,
        fault_code: str | None = None,
    ) -> None:
        key = oc_seat.escalate_unsettled(
            row["id"],
            reason,
            store=store,
            row=row,
            detail=detail,
            fault_code=fault_code,
            env=env,
            attested_actor=True,
        )
        ledger["desk"].append(key)

    native: dict[str, dict[str, Any]] = {}
    for engine in HOST_ENGINES:
        population = _items(room.running_sessions(engine=engine, live=False))
        population += _items(room.stopped_undrained_sessions(engine))
        for row in population:
            sid = row["id"]
            proc = read_process(row["pid"], row["pid_start"], row["boot_id"])
            row["process"] = proc
            if proc == "not known":
                disp = dispositions.get(sid)
                if disp is not None and disp["generation"] == row["generation"]:
                    ledger["suppressed"].append({"session": sid, "disposition": disp["disposition"]})
                else:
                    escalate(row, "process_not_known", {"process": proc})
            elif proc == "alive" and row["live_state"] == "stopped":
                with store.write("state") as tx:
                    sessions.mark_running(tx, session=sid, actor=ACTOR, reconcile=True, now=ts)
                row["live_state"] = "running"
                ledger["reconciled"].append(sid)
            elif proc == "gone" and row["live_state"] == "running":
                with store.write("state") as tx:
                    sessions.mark_stopped(tx, session=sid, cause="gone", actor=ACTOR, now=ts)
                row["live_state"] = "stopped"
                ledger["reconciled"].append(sid)
            if row["live_state"] == "running":
                native[sid] = row

    server_row = {
        "id": "opencode-server",
        "engine": "opencode",
        "generation": datetime.fromtimestamp(ts, timezone.utc).date().isoformat(),
    }
    opencode: dict[str, dict[str, Any]] = {}
    active: set[str] = set()
    try:
        _, roster = oc_client.oc_status()
        active = set(roster)
    except (OSError, oc_client.OpenCodeError) as exc:
        escalate(server_row, "unreachable", str(exc))
    else:
        opencode = {
            row["id"]: row for row in _items(room.running_sessions(engine="opencode", live=False))
        }
        for sid in active:
            answer = room.session(sid, live=False)
            if answer.get("code") == "not_found":
                continue
            row = _data(answer)
            if row["engine"] != "opencode":
                continue
            with store.write("state") as tx:
                if row["live_state"] == "stopped":
                    sessions.mark_running(tx, session=sid, actor=ACTOR, reconcile=True, now=ts)
                    ledger["reconciled"].append(sid)
                sessions.touch_activity(tx, sid, ts)
            row["live_state"], row["last_activity_at"] = "running", max(row["last_activity_at"] or 0, ts)
            opencode[sid] = row
        for sid in list(opencode):
            row = opencode[sid]
            if sid not in active and row["ended_by_act"]:
                with store.write("state") as tx:
                    fresh = room.session(sid, tx=tx, live=False)
                    if fresh.get("ok") and fresh["data"]["live_state"] == "running" and fresh["data"]["ended_by_act"]:
                        sessions.mark_stopped(tx, session=sid, cause="gone", actor=ACTOR, now=ts)
                        row["live_state"] = "stopped"
                        ledger["reconciled"].append(sid)
                        del opencode[sid]

    warm = {row["session"] for row in _items(room.warm_bases(active_after=ts))}
    for sid, row in {**native, **opencode}.items():
        role = row["role"]
        if role not in role_limits:
            raise seat_roles.InvalidSeatRolesConfig(f"No lifecycle inactivity limit is configured for role {role!r}.")
        idle_limit = engine_limits.get(row["engine"], role_limits[role])
        if row["holds_seat"] and row["seat"] in STANDING_SEATS:
            try:
                with store.write(close_write_modules()) as tx:
                    due = sessions.seat_cutoff_due(tx, sid, ts)
            except StateRefused as exc:
                if exc.code != "cutoff_not_elapsed":
                    raise
                due = False
            if due:
                result = oc_standing.recover(
                    role=row["seat"].split(":", 1)[1], replace_holder=sid, actor=ACTOR,
                    store=store, room=room, env=env, host=host, now=ts,
                )
                ledger["replaced"].append({"session": sid, "result": result})
                _cutoff_notice(store, row, result, env=env, now=ts)
                continue
        desk_cutoff = (
            role == "desk-run" and not row["holds_seat"] and row["started_at"] is not None
            and ts - row["started_at"] >= cutoff
        )
        if not desk_cutoff:
            if sid in warm:
                continue
            disp = dispositions.get(sid)
            if disp is not None and disp["disposition"] == "kept" and disp["generation"] == row["generation"]:
                ledger["kept"].append(sid)
                continue
            if row["engine"] == "opencode":
                if sid in active:
                    continue
                try:
                    recent = oc_client.oc_recent_messages(sid, n=1)
                except oc_client.OpenCodeError as exc:
                    if exc.status == 404:
                        with store.write("state") as tx:
                            sessions.mark_stopped(tx, session=sid, cause="gone", actor=ACTOR, now=ts)
                    else:
                        escalate(server_row, "unreachable", str(exc))
                    continue
                except OSError as exc:
                    escalate(server_row, "unreachable", str(exc))
                    continue
                activity = _recent_activity(recent[0]) if recent else None
                if activity is not None:
                    with store.write("state") as tx:
                        sessions.touch_activity(tx, sid, activity)
                    row["last_activity_at"] = max(row["last_activity_at"] or 0, activity)
            else:
                if row["process"] != "alive":
                    continue
                if row["engine"] == "claude":
                    turn = _read_claude_turn(row, row["process"])
                else:
                    with store.read_snapshot() as snap:
                        turn, _ = room._neon_turn(row, row["process"], reader=snap)
                if turn in ("running", "waiting (requires action)", "prompt open"):
                    continue
                if turn == "not known":
                    if row["last_activity_at"] is not None and ts - row["last_activity_at"] >= idle_limit:
                        escalate(row, "turn_not_known", {"turn": turn})
                    continue
            if row["last_activity_at"] is None or ts - row["last_activity_at"] < idle_limit:
                continue
        try:
            result = oc_seat.stop_session(
                sid, store=store, room=room, host=host, env=env, attested_actor=True,
                entry_point="oc_lifecycle.rule_b" if desk_cutoff else "oc_lifecycle.rule_c",
            )
        except (oc_backend.SeatError, RuntimeError, OSError, oc_client.OpenCodeError) as exc:
            if isinstance(exc, oc_backend.SeatError) and exc.code in ("unknown_coverage", "room_unreadable"):
                raise StoreError(str(exc)) from exc
            fault_code = (
                "host_unreachable"
                if isinstance(exc, oc_backend.SeatError) and exc.exit_code == oc_backend.EXIT_NO_HOST
                else (
                    exc.code.strip()
                    if isinstance(exc, (oc_backend.SeatError, oc_seat.EngineStopFailed))
                    and isinstance(exc.code, str)
                    and exc.code.strip()
                    else type(exc).__name__
                )
            )
            escalate(
                row,
                "stop_not_known",
                {"type": type(exc).__name__, "message": str(exc)},
                fault_code=fault_code,
            )
            continue
        ledger["stopped"].append({"session": sid, "result": result})
        if result.get("desk_item"):
            ledger["desk"].append(result["desk_item"])
        if desk_cutoff:
            _cutoff_notice(store, row, result, env=env, now=ts)
    return ledger


def _cutoff_notice(store, row, result, *, env, now):
    Mail(store).send(
        kind="notice", to="role:primary", key=f"seat-cutoff:{row['id']}",
        body=f"The lifecycle seat cutoff acted on session {row['id']}. Exact result: {json.dumps(result, default=str)}.",
        delivery="steer", wake="now", attested_actor=True, act="notice", env=env, now=now,
    )


# @beacon[
#   id=oc-lifecycle@handle_unsettled,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=One Desk/Manager handler act for unknown Claude/Neon sessions (rev 7 [ap:PA86LX]): --settle enforces stopped state (else refuses session_not_stopped pointing to oc.sh seat close), cross-boot carried_boot proof or same-boot live-absence probes (read_process, census.scope_emptied, census.by_binding for CC_CONTEXT/AGY_CONTEXT) before committing disposition='settled' via engine.operations.store.record_lifecycle_disposition; --keep and --clear delegate directly on authority alone.,
# ]
def handle_unsettled(
    store: Store,
    *,
    session: str,
    action: str,
    reason: str | None = None,
    expected_generation: int | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
    proc: Path | None = None,
    boot_id_path: Path | None = None,
    cgroup_root: Path | None = None,
) -> dict[str, Any]:
    """Execute `--settle`, `--keep`, or `--clear` on one session through `engine.operations.store`."""
    if action == "clear":
        return clear_lifecycle_disposition(
            store,
            session=session,
            expected_generation=expected_generation,
            caller=caller,
            env=env,
            now=now,
        )
    if action == "keep":
        return record_lifecycle_disposition(
            store,
            session=session,
            disposition="kept",
            reason="" if reason is None else reason,
            expected_generation=expected_generation,
            caller=caller,
            env=env,
            now=now,
        )
    if action != "settle":
        raise StateRefused("invalid_argument", f"action must be 'settle', 'keep', or 'clear', got {action!r}")

    if not isinstance(reason, str) or not reason.strip():
        raise StateRefused("invalid_argument", "reason must be a non-empty string")
    if expected_generation is not None and (type(expected_generation) is not int or expected_generation < 1):
        raise StateRefused(
            "invalid_argument",
            f"expected_generation must be an integer >= 1, got {expected_generation!r}",
        )

    room = Room.over(store)
    sess_ans = room.session(session, live=False)
    if not sess_ans.get("ok"):
        code = "no_session_row" if sess_ans.get("code") in ("not_found", "no_session_row") else str(sess_ans.get("code"))
        raise StateRefused(code, str(sess_ans.get("message")))
    row = sess_ans["data"]
    engine = str(row["engine"])
    if engine not in HOST_ENGINES:
        raise StateRefused(
            "invalid_argument",
            f"session {session!r} has engine {engine!r}; lifecycle dispositions apply only to "
            f"Claude and Neon sessions (use `oc.sh seat close {session}` for OpenCode)",
        )
    gen = row.get("generation")
    if type(gen) is not int or gen < 1:
        raise StateRefused("generation_not_recorded", f"session {session!r} has no recorded positive generation")
    if expected_generation is not None and gen != expected_generation:
        raise StateRefused(
            "stale_generation",
            f"session {session!r} is on generation {gen}, expected {expected_generation}",
        )
    if row.get("purge_state") == "purged":
        raise StateRefused("session_deleted", f"session {session!r} is already purged")
    if row.get("live_state") != "stopped":
        raise StateRefused(
            "session_not_stopped",
            f"session {session!r} is {row.get('live_state')!r}, not 'stopped'; "
            f"run `oc.sh seat close {session}` first",
        )

    drained_gen = row.get("drained_generation")
    if isinstance(drained_gen, int) and not isinstance(drained_gen, bool) and drained_gen >= gen:
        receipt = record_lifecycle_disposition(
            store,
            session=session,
            disposition="settled",
            reason=reason,
            expected_generation=gen,
            caller=caller,
            env=env,
            now=now,
        )
        return {
            **receipt,
            "probe": {
                "ended_on_later_boot": False,
                "process": "gone",
                "run_scope": None,
                "binding_pids": [],
                "binding_unknown_count": 0,
            },
        }

    eff_proc = process_state.PROC if proc is None else Path(proc)
    eff_boot_path = process_state.BOOT_ID_PATH if boot_id_path is None else Path(boot_id_path)
    eff_cg_root = census._CGROUP_ROOT if cgroup_root is None else Path(cgroup_root)

    current_boot = process_state._read_boot_id(eff_boot_path)
    cutover_ans = room.cutover()
    cutover_boot: str | None = None
    if cutover_ans.get("ok") and isinstance(cutover_ans.get("data"), Mapping):
        raw_cb = cutover_ans["data"].get("boot_id")
        if isinstance(raw_cb, str) and raw_cb.strip():
            cutover_boot = raw_cb.strip()
    elif not cutover_ans.get("ok") and cutover_ans.get("code") != "not_found":
        raise StateRefused("store_read_error", str(cutover_ans.get("message")))

    row_boot = row.get("boot_id")
    ended_on_later_boot = False
    if current_boot:
        if isinstance(row_boot, str) and row_boot.strip():
            ended_on_later_boot = current_boot != row_boot.strip()
        elif row_boot is None and cutover_boot is not None:
            ended_on_later_boot = current_boot != cutover_boot

    if ended_on_later_boot:
        probe: dict[str, Any] = {
            "ended_on_later_boot": True,
            "process": "gone" if (isinstance(row_boot, str) and row_boot.strip()) else "not known",
            "run_scope": "emptied" if (isinstance(row.get("run_scope"), str) and row["run_scope"].strip()) else None,
            "binding_pids": [],
            "binding_unknown_count": 0,
        }
    else:
        proc_state = read_process(
            row.get("pid"),
            row.get("pid_start"),
            row_boot,
            proc=eff_proc,
            boot_id_path=eff_boot_path,
        )
        if proc_state == "alive":
            raise StateRefused(
                "process_still_alive",
                f"session {session!r} generation {gen} witness pid {row.get('pid')} is still alive",
            )
        run_scope = row.get("run_scope")
        scope_state: str | None = None
        if isinstance(run_scope, str) and run_scope.strip():
            scope_state = census.scope_emptied(
                run_scope,
                recorded_boot_id=row_boot,
                boot_id_path=eff_boot_path,
                cgroup_root=eff_cg_root,
            )
            if scope_state == "populated":
                raise StateRefused(
                    "run_scope_populated",
                    f"session {session!r} generation {gen} run_scope {run_scope!r} is still populated",
                )
        env_prefix = "CC_CONTEXT" if engine == "claude" else "AGY_CONTEXT"
        binding = census.by_binding(
            session,
            gen,
            proc=eff_proc,
            pid_start=row.get("pid_start"),
            boot_id=row_boot,
            boot_id_path=eff_boot_path,
            env_prefix=env_prefix,
        )
        binding_pids = [int(p["pid"]) for p in binding["processes"]]
        if binding_pids:
            raise StateRefused(
                "binding_process_alive",
                f"live {env_prefix} process(es) found for {session!r} generation {gen}: {binding_pids}",
            )
        probe = {
            "ended_on_later_boot": False,
            "process": proc_state,
            "run_scope": scope_state,
            "binding_pids": binding_pids,
            "binding_unknown_count": len(binding["unknown_proc_entries"]),
        }

    receipt = record_lifecycle_disposition(
        store,
        session=session,
        disposition="settled",
        reason=reason,
        expected_generation=gen,
        caller=caller,
        env=env,
        now=now,
    )
    return {**receipt, "probe": probe}


def cmd_run(args: argparse.Namespace, *, store: Store | None = None, out: TextIO = sys.stdout) -> int:
    owned = store is None
    current = Store.open() if owned else store
    try:
        if owned:
            operations_schema.ensure(current)
        result = run_pass(current, env=os.environ)
        if args.json:
            print(json.dumps(result, default=str, sort_keys=True), file=out)
        else:
            print(
                f"Lifecycle pass: reconciled {len(result['reconciled'])}, stopped {len(result['stopped'])}, "
                f"replaced {len(result['replaced'])}, Desk items {len(result['desk'])}.",
                file=out,
            )
        return 0
    except (StoreError, sqlite3.Error, StateRefused, seat_roles.InvalidSeatRolesConfig) as exc:
        print(f"Lifecycle pass failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if owned:
            current.close()


def cmd_handle(args: argparse.Namespace, *, store: Store | None = None, out: TextIO = sys.stdout) -> int:
    owned = store is None
    current = Store.open() if owned else store
    try:
        if owned:
            operations_schema.ensure(current)
        action = "settle" if args.settle else ("keep" if args.keep else "clear")
        result = handle_unsettled(
            current,
            session=args.session,
            action=action,
            reason=getattr(args, "reason", None),
            expected_generation=args.generation,
            env=os.environ,
        )
        if args.json:
            print(json.dumps(result, default=str, sort_keys=True), file=out)
        else:
            print(
                f"{result['session']}: {result['status']}"
                + (f" (g{result['generation']})" if result.get("generation") is not None else ""),
                file=out,
            )
        return 0
    except (StoreError, sqlite3.Error, StateRefused) as exc:
        print(f"Lifecycle handle failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if owned:
            current.close()


def cmd_holds(args: argparse.Namespace, *, store: Store | None = None, out: TextIO = sys.stdout) -> int:
    owned = store is None
    current = Store.reader(default_path(), raise_on_stale=True) if owned else store
    try:
        room = Room.over(current)
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            ans = room.lifecycle_dispositions(
                active_only=True,
                disposition=args.disposition,
                limit=200,
                cursor=cursor,
            )
            items.extend(_items(ans))
            if not ans.get("has_more"):
                break
            cursor = ans.get("next_cursor")
        payload = {"ok": True, "count": len(items), "items": items}
        if args.json:
            print(json.dumps(payload, default=str, sort_keys=True), file=out)
        else:
            if not items:
                print("No active lifecycle dispositions.", file=out)
            else:
                for item in items:
                    print(
                        f"{item['session']} g{item['generation']} [{item['disposition']}] "
                        f"by={item['decided_by']} — {item['reason']}",
                        file=out,
                    )
        return 0
    except (StoreError, sqlite3.Error, StateRefused, ValueError) as exc:
        print(f"Lifecycle holds failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if owned:
            current.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oc.sh lifecycle", description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)

    run = verbs.add_parser("run", help="Run one periodic lifecycle pass.")
    run.add_argument("--json", action="store_true")

    handle = verbs.add_parser("handle", help="Settle, keep, or clear an unsettled Claude/Neon session.")
    handle.add_argument("session", help="Session id to handle.")
    mode = handle.add_mutually_exclusive_group(required=True)
    mode.add_argument("--settle", action="store_true", help="Record a stopped, physically verified absent session as settled.")
    mode.add_argument("--keep", action="store_true", help="Record an unsafe-to-close session as kept with a reason.")
    mode.add_argument("--clear", action="store_true", help="Clear a recorded lifecycle disposition.")
    oc_common.prose_flag(handle, "--reason", required=False, help="Reason for settling or keeping the session.")
    handle.add_argument("--generation", type=int, default=None, help="Expected recorded generation (CAS).")
    handle.add_argument("--json", action="store_true")

    holds = verbs.add_parser("holds", help="List active lifecycle dispositions (settled and kept).")
    holds.add_argument("--disposition", choices=("kept", "settled"), default=None)
    holds.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.verb == "run":
        return cmd_run(args)
    if args.verb == "handle":
        return cmd_handle(args)
    return cmd_holds(args)


if __name__ == "__main__":
    raise SystemExit(main())
