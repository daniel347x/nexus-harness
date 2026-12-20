#!/usr/bin/env python3
"""oc.sh park — the hourly idle park (spec [ap:8A9S5O] rev 14, `oc-park.service`, actor `job:oc-park`, act `idle_park`).

Usage:
    oc.sh park run [--json]     one pass (ExecStart of oc-park.service)
    oc.sh park install          write and enable oc-park.service + oc-park.timer for the registry's manager

One pass, two read phases through Room, one writer:

- **Phase 1, new idle parks.** `Room.active_sessions(engine, live=False)` for Claude and Neon. A row is a candidate
  only when its stored `idle_at` (written by `sessions.record_process` / `record_output` alone) is at least
  `[park].idle_s` old and it is not a warm base retained now (`Room.warm_bases(active_after=now)`). A null `idle_at`
  is a skip, never a guess. Core `sessions.park(reason='idle')` takes the bound reader `Room.idle_park_reader()` and
  re-checks owed work, rings, warm retention, stand-down, in-flight messages and the exact engine idle-turn proof
  inside its own transaction; any refusal is a skip. A committed park is followed by the existing stop.
- **Phase 2, the stop that did not finish.** `Room.parked_sessions(reason='idle')`: a committed idle park whose
  parked generation is still undrained (`stop_owed`, Core `sessions.park_stop_owed`) gets the existing attested stop
  actuator again, with no second park write and no flag clear. A process 'not known' is reported, not retried.

`[park].idle_s` is required (integer >= 3600); absent or lower, the job refuses before any read. OpenCode is never
idle-parked. Nothing here writes or clears `close_requested_at`.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable, Mapping, TextIO

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, park_write_modules, sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
from published_source import stable_entry  # noqa: E402
import seat_roles  # noqa: E402

ACTOR = ("job", "oc-park")
HOST_ENGINES: tuple[str, ...] = ("claude", "antigravity")
UNITS = ("oc-park.service", "oc-park.timer")
UNIT_DIR = Path("/etc/systemd/system")


def _require_actor(env: Mapping[str, Any] | None) -> None:
    """Fail closed unless this process is attested job:oc-park listing act idle_park."""
    try:
        unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise StateRefused(err.code, err.message) from None
    if tuple(unit) != ACTOR:
        raise StateRefused("no_authority", f"oc.sh park runs only as job:oc-park, got {unit[0]}:{unit[1]}")
    row = actors.get("oc-park.service")
    if row is None or "idle_park" not in row["acts"]:
        raise StateRefused("act_not_listed", "job:oc-park does not list act 'idle_park' in config/field_ownership.toml")


def _room_items(answer: Mapping[str, Any], what: str) -> list[dict[str, Any]]:
    if not isinstance(answer, Mapping) or answer.get("ok") is not True:
        err = (answer or {}).get("error") if isinstance(answer, Mapping) else None
        raise StateRefused("store_read_error", f"{what}: {err or answer!r}")
    return list(answer.get("items") or [])


# @beacon[
#   id=oc-park@run_pass,
#   slice_labels=opc-session-lifecycle,opc-optimizer-clock,opc-claude-host-sessions,opc-neon-host,
#   kind=ast,
#   comment=One hourly idle-park pass (job:oc-park, act idle_park; spec [ap:8A9S5O] rev 14): fail-closed [park].idle_s >= 3600 and attestation before any read; phase 1 reads Room.active_sessions for Claude/Neon, skips warm bases retained now (Room.warm_bases(active_after=now)), null or recent idle_at, then calls Core sessions.park(reason='idle') with Room.idle_park_reader() in park_write_modules() (every in-tx refusal is a skip) and the existing stop when stop_owed; phase 2 drains Room.parked_sessions(reason='idle') via has_more/next_cursor, refusing a non-advancing cursor, and retries the existing stop actuator for undrained parked generations (process not known reported, not retried) with no park rewrite and no flag clear.,
# ]
def run_pass(
    store: Store,
    *,
    env: Mapping[str, Any] | None = None,
    host: Any = None,
    connect: Callable[[], Any] | None = None,
    now: float | None = None,
    idle_s: int | None = None,
) -> dict[str, Any]:
    """Run one idle-park pass, paging every stop retry with an advancing cursor, and return its ledger."""
    import time

    import oc_seat

    threshold = seat_roles.park_idle_seconds() if idle_s is None else idle_s
    if type(threshold) is not int or threshold < 3600:
        raise seat_roles.InvalidSeatRolesConfig(f"[park].idle_s must be an integer >= 3600, not {threshold!r}")
    _require_actor(env)
    ts = time.time() if now is None else float(now)
    room = Room(store)
    conn = host

    def stop(engine: str, sid: str, generation: Any) -> str | None:
        nonlocal conn
        if conn is None:
            if connect is not None:
                conn = connect()
            else:
                import oc_backend

                conn = oc_backend.connect(require_seats=False, wait=True)
        try:
            oc_seat._stop_session_engine(engine, sid, generation, host=conn)
        except RuntimeError as exc:
            return str(exc)
        return None

    ledger: dict[str, Any] = {"parked": [], "skipped": [], "retried": [], "stop_failed": [], "not_known": []}
    warm = {item["session"] for item in _room_items(room.warm_bases(active_after=ts), "Room.warm_bases")}
    reader = room.idle_park_reader()
    stopped_now: set[str] = set()

    # Phase 1: new idle parks among active rows.
    for engine in HOST_ENGINES:
        for row in _room_items(room.active_sessions(engine=engine, live=False), f"Room.active_sessions({engine})"):
            sid = str(row["id"])
            idle_at = row.get("idle_at")
            if sid in warm:
                ledger["skipped"].append({"session": sid, "code": "warm_base_retained"})
                continue
            if idle_at is None:
                ledger["skipped"].append({"session": sid, "code": "idle_at_not_recorded"})
                continue
            if ts - float(idle_at) < threshold:
                continue
            try:
                with store.write(park_write_modules()) as tx:
                    parked = state_sessions.park(
                        tx, session=sid, reason="idle", attested_actor=True, env=env, idle_reader=reader, now=ts,
                    )
            except StateRefused as exc:
                ledger["skipped"].append({"session": sid, "code": exc.code})
                continue
            ledger["parked"].append({"session": sid, "engine": engine, "generation": parked["parked_generation"]})
            state_sessions.wait_for_no_passing(store, session=sid)
            if parked["stop_owed"]:
                stopped_now.add(sid)
                failure = stop(engine, sid, parked["parked_generation"])
                if failure is not None:
                    ledger["stop_failed"].append({"session": sid, "detail": failure})

    # Phase 2: committed idle parks whose parked generation is still undrained get the existing stop again.
    for engine in HOST_ENGINES:
        cursor: str | None = None
        while True:
            page = room.parked_sessions(reason="idle", engine=engine, limit=500, cursor=cursor, live=False)
            for row in _room_items(page, f"Room.parked_sessions(idle, {engine})"):
                sid = str(row["id"])
                if sid in stopped_now or not row.get("stop_owed"):
                    continue
                if row.get("process") == "not known":
                    ledger["not_known"].append({"session": sid})
                    continue
                failure = stop(engine, sid, row.get("parked_generation"))
                ledger["retried"].append({"session": sid, "ok": failure is None})
                if failure is not None:
                    ledger["stop_failed"].append({"session": sid, "detail": failure})
            if not page["has_more"]:
                break
            next_cursor = page["next_cursor"]
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                raise RuntimeError("Room.parked_sessions returned has_more without an advancing next_cursor")
            cursor = next_cursor
    return ledger


def cmd_run(a: argparse.Namespace, *, store: Store | None = None, out: TextIO = sys.stdout) -> int:
    owned = store is None
    active = Store.open() if owned else store
    try:
        try:
            ledger = run_pass(active, env=os.environ)
        except (StateRefused, seat_roles.InvalidSeatRolesConfig) as exc:
            code = getattr(exc, "code", "park_unconfigured")
            print(f"❌ {code}: {getattr(exc, 'message', exc)}", file=sys.stderr)
            return 1
        if getattr(a, "json", False):
            print(json.dumps(ledger, sort_keys=True), file=out)
        else:
            print(
                f"park: parked={len(ledger['parked'])} skipped={len(ledger['skipped'])} "
                f"retried={len(ledger['retried'])} stop_failed={len(ledger['stop_failed'])} "
                f"not_known={len(ledger['not_known'])}",
                file=out,
            )
        return 1 if ledger["stop_failed"] else 0
    finally:
        if owned:
            active.close()


def unit_text(name: str, *, user: str | None = None, home: str | None = None) -> str:
    """Render one oc-park systemd unit template with canonical stable paths."""
    import pwd

    entry = pwd.getpwuid(os.getuid())
    user, home = user or entry.pw_name, home or entry.pw_dir
    return (
        (HERE / "systemd" / name)
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=__file__)))
        .replace("@USER@", user)
        .replace("@HOME@", home)
        .replace("@REPO@", str(stable_entry("", origin=__file__)))
    )


def install_commands(unit_dir: Path | None = None, *, registry_path: Path | None = None) -> list[list[str]]:
    """Commands `install` runs for the registry-declared manager: write units, chmod 0644, daemon-reload, enable --now."""
    import oc_tripwire

    row = oc_tripwire.check_timer_registry_for_enable(
        "oc-park.timer", timer_path=HERE / "systemd" / "oc-park.timer", registry_path=registry_path,
    )
    if row["manager"] != "system":
        raise ValueError(f"oc-park.timer must be declared with manager='system', got {row['manager']!r}")
    target_dir = UNIT_DIR if unit_dir is None else Path(unit_dir)
    commands: list[list[str]] = []
    for name in UNITS:
        target = target_dir / name
        commands += [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)]]
    return commands + [
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", "oc-park.timer"],
    ]


def cmd_install(a: argparse.Namespace) -> int:
    import subprocess

    for cmd in install_commands():
        stdin = None
        if cmd[:3] == ["sudo", "-n", "tee"]:
            stdin = unit_text(Path(cmd[3]).name)
        done = subprocess.run(cmd, input=stdin, text=True, capture_output=True)
        if done.returncode != 0:
            print(f"❌ install step failed: {' '.join(cmd)}: {(done.stderr or done.stdout).strip()}", file=sys.stderr)
            return 1
    print("installed oc-park.service + oc-park.timer")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh park", description=__doc__.split("\n\n", 1)[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    run_p = sub.add_parser("run", help="one hourly idle-park pass (job:oc-park)")
    run_p.add_argument("--json", action="store_true")
    sub.add_parser("install", help="write and enable oc-park.service + oc-park.timer")
    a = parser.parse_args(argv)
    if a.verb == "run":
        return cmd_run(a)
    return cmd_install(a)


if __name__ == "__main__":
    raise SystemExit(main())
