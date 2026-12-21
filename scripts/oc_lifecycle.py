#!/usr/bin/env python3
"""oc.sh lifecycle run — reconcile engine facts, then apply the role inactivity rules."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
import sys
import time
from typing import Any, Mapping, TextIO

from engine import identity
from engine.identity import IdentityRefused
from engine.msg.store import Mail
from engine.room import _ENGINES, Room, _read_claude_turn
from engine.state import StateRefused, close_write_modules, sessions
from engine.state.process import read_process
from engine.store import Store, StoreError
import oc_client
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


# @beacon[
#   id=oc-lifecycle@escalate_unsettled,
#   slice_labels=opc-session-lifecycle,opc-desk-rulings,
#   kind=ast,
#   comment=Send one keyed lifecycle ask through the caller's existing Mail attestation. Preserve the session witness and exact failing result, offer the four existing manual actions, and never wait for the Desk.,
# ]
def escalate_unsettled(
    store: Store, row: Mapping[str, Any], reason: str, *,
    detail: Any = None, env: Mapping[str, Any] | None = None,
    attested_actor: bool = True, now: float | None = None, key: str | None = None,
) -> int:
    """File the unsettled fact once; the unique Mail key owns deduplication."""
    sid = row["id"]
    witness = {field: row.get(field) for field in ("pid", "pid_start", "boot_id", "run_scope")}
    body = (
        f"Session {sid}; engine {row.get('engine')}; role {row.get('role')}; "
        f"program {row.get('program')}; seat {row.get('seat')}.\n"
        f"Witness: {json.dumps(witness, sort_keys=True)}.\n"
        f"Failing check: {reason}.\nExact result: {json.dumps(detail, sort_keys=True, default=str)}.\n"
        "Available actions: retry the stop, resume by hand, purge, or replace the holder."
    )
    kwargs = {"act": "desk_escalate"} if attested_actor else {}
    item, _ = Mail(store).send(
        kind="ask", to="role:desk",
        key=key or f"lifecycle-unsettled:{sid}:{row.get('generation')}:{reason}",
        body=body, delivery="steer", wake="now", attested_actor=attested_actor,
        env=env, now=now, **kwargs,
    )
    return int(item["id"])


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
#   comment=The one five-minute lifecycle look for all three engines: validate role and per-engine idle configuration and actor, reconcile running plus act-stopped undrained host rows and one OpenCode active roster, then apply stuck-holder replacement, desk-run cutoff and engine-override/role inactivity in order. Read only stored host activity and engine turn reports, use the shared stop door, and hand unsettled facts to the Desk without blocking other rows. The stop door owns its own keyed stop-failure item.,
# ]
def run_pass(
    store: Store, *, env: Mapping[str, Any] | None = None,
    host: Any = None, now: float | None = None,
) -> dict[str, Any]:
    """Correct the recorded state, then stop only under the locked ordered rules."""
    import oc_seat
    import oc_standing

    role_limits, engine_limits = _limits()
    cutoff = seat_roles.seat_cutoff_seconds()
    _require_actor(env)
    ts = time.time() if now is None else float(now)
    room = Room(store, clock=lambda: ts)
    ledger: dict[str, Any] = {"code": 0, "reconciled": [], "stopped": [], "replaced": [], "desk": []}

    def escalate(row, reason, detail=None, key=None):
        mid = escalate_unsettled(store, row, reason, detail=detail, key=key, env=env, now=ts)
        ledger["desk"].append(mid)

    native: dict[str, dict[str, Any]] = {}
    for engine in HOST_ENGINES:
        population = _items(room.running_sessions(engine=engine, live=False))
        population += _items(room.stopped_undrained_sessions(engine))
        for row in population:
            sid = row["id"]
            proc = read_process(row["pid"], row["pid_start"], row["boot_id"])
            row["process"] = proc
            if proc == "not known":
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

    server_row = {"id": "opencode-server", "engine": "opencode"}
    server_key = (
        "lifecycle-unsettled:opencode-server:"
        f"{datetime.fromtimestamp(ts, timezone.utc).date().isoformat()}:unreachable"
    )
    opencode: dict[str, dict[str, Any]] = {}
    active: set[str] = set()
    try:
        _, roster = oc_client.oc_status()
        active = set(roster)
    except (OSError, oc_client.OpenCodeError) as exc:
        escalate(server_row, "unreachable", str(exc), server_key)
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
                        escalate(server_row, "unreachable", str(exc), server_key)
                    continue
                except OSError as exc:
                    escalate(server_row, "unreachable", str(exc), server_key)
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
        result = oc_seat.stop_session(
            sid, store=store, room=room, host=host, env=env, attested_actor=True,
        )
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


def cmd_run(args: argparse.Namespace, *, store: Store | None = None, out: TextIO = sys.stdout) -> int:
    owned = store is None
    current = Store.open() if owned else store
    try:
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
    except (StoreError, StateRefused, seat_roles.InvalidSeatRolesConfig) as exc:
        print(f"Lifecycle pass failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if owned:
            current.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh lifecycle", description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    run = verbs.add_parser("run", help="Run one periodic lifecycle pass.")
    run.add_argument("--json", action="store_true")
    return cmd_run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
