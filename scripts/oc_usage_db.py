#!/usr/bin/env python3
"""Permanent per-response usage ledger on schema v8 with Room + engine decoders.

    oc.sh usage_db migrate [--db PATH]          # once at coordinated activation
    oc.sh usage_db build --since 48h
    oc.sh usage_db report --since 48h --program '[ap:ZN65YR]'
    oc.sh usage_db report --role implementer --model glm --hours-per-week 40
    oc.sh usage_db pace [--aim PERCENT]         # display-only pace from latest provider reading
    oc.sh usage_db speed --since 14d            # tokens a second by model and context band
    oc.sh usage_db speed --running              # last-hour seats, flagged against their model's median
    oc.sh usage_db rates --since 14d --json
    oc.sh usage_db sample
    oc.sh usage_db query 'SELECT * FROM calls LIMIT 5'
    oc.sh usage_db backup                       # one compressed copy into the Manager Library
    oc.sh usage_db horizon [--apply]            # daily detail fold; a plan unless --apply is given
    oc.sh usage_db phases                       # stamp phase and activity on every loaded call
    oc.sh usage_db lines [--program '[ap:X]']   # relabel every session's line and kind from Room
    oc.sh usage_db reclass                      # re-class every stored tool call under current rules
    oc.sh usage_db import_rows --from PATH      # import taxonomy read rows beside stamps
    oc.sh usage_db timers --install             # every-5-min sample, every-15-min build, daily backup

Build, sample, backup and phases are quiet on success; --json prints the compact receipt.
Report, speed, rates, pace and query print requested data. Source stores and transcripts
are read-only.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time

import oc_tripwire
from published_source import stable_entry
from usage_db_login import BUILD_KEY, ingest_proxy_login_observations
from usage_db_neon import ingest_neon
from usage_db_prices import CatalogLoadError, load_catalog, price_calls, seed_prices
from usage_db_refusals import ingest_refusals
from usage_db_report import make_rates, make_report, make_speed_report, render, render_rates, render_speed
from usage_db_sources import (
    NOT_PERSISTED,
    TAP,
    classify_sessions,
    discover_sessions,
    ingest_opencode,
    ingest_tap,
    retire_tap_files,
    settle_sessions,
)
from usage_db_store import (
    DEFAULT_DB,
    SCHEMA_VERSION,
    UsageSchemaMismatchError,
    connect,
    migrate_v8,
    record_meter_build,
    schema_version,
    state_get,
    state_put,
    update_session_bounds,
)


def stamp(value, now):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smhdw])", value)
    if match:
        return now - float(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[match[2]]
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("Timestamps need a timezone")
    return at.timestamp()


def _open_room():
    from engine.room import Room

    return Room.open()


def _close_room(room) -> None:
    if hasattr(room, "close"):
        room.close()
    elif hasattr(room, "store") and hasattr(room.store, "close"):
        room.store.close()


# @beacon[
#   id=usage-db@build,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Usage ledger build on schema v8: verifies PRAGMA user_version == 8, discovers sessions via Room.sessions_born, ingests unsettled OpenCode/Claude/Neon sessions through native decoders, folds dated tap, R11 login, F4/R11 refusals, phases, lines, direct catalog prices (named error preserving unpriced calls on failure), quota sample, bounds, owner-fact settlement (with the Neon final-read callback checking this target's actual errors/unavailable receipt and raising before existing settlement handling), and writes the builds + N-5 meter_builds rows (canonical gap set + predecessor-compared changed bit + finished_at) at the build commit, then post-commit retires closed-day tap files and runs run_daily + incremental_vacuum.,
# ]
def build(
    db,
    args,
    since,
    until,
    *,
    room=None,
    request=None,
    catalog_fetcher=None,
    mail_send=None,
    sampler=None,
    registry_path=None,
):
    """Run one usage build on schema v8 over Room + engine decoders, checking target Neon final-read errors before settlement."""
    from usage_db_claude import ingest_claude
    from usage_db_horizon import run_daily
    from usage_db_lines import label_lines
    from usage_db_phases import stamp_phases
    from usage_db_quota import sample

    found_version = schema_version(db)
    if found_version != SCHEMA_VERSION:
        raise UsageSchemaMismatchError(
            f"usage_schema_mismatch: expected user_version={SCHEMA_VERSION}, found {found_version}"
        )

    started = time.time()
    requested_since = since
    last = db.execute("SELECT MAX(until) FROM builds WHERE completed_at IS NOT NULL AND until<=?", (until,)).fetchone()[0]
    if last is not None:
        since = min(since, last)
    program_arg = getattr(args, "program", None)
    tap_path = getattr(args, "tap", TAP)
    receipt = {"since": since, "until": until, "program": program_arg, "warnings": []}
    if since != requested_since:
        receipt["requested_since"] = requested_since
    before = db.execute("SELECT count(*) FROM calls").fetchone()[0]

    owns_room = room is None
    active_room = _open_room() if owns_room else room
    try:
        receipt["discovery"] = discover_sessions(db, active_room, until)
        receipt["opencode"] = ingest_opencode(db, active_room, request=request, mail_send=mail_send)
        receipt["claude"] = ingest_claude(db, active_room)
        receipt["neon"] = ingest_neon(db, active_room)
        receipt["classification"] = classify_sessions(db, active_room)

        unsettled_sids = [
            r[0]
            for r in db.execute(
                "SELECT session_id FROM ingest_sessions WHERE settled_at IS NULL ORDER BY discovered_at, session_id"
            )
        ]
        receipt["tap"] = ingest_tap(db, tap_path, since, until)
        receipt["login"] = ingest_proxy_login_observations(db, active_room, unsettled_sids, until=until)
        receipt["refusals"] = ingest_refusals(db, active_room, unsettled_sids, until=until)
        receipt["phases"] = stamp_phases(db, since, until, room=active_room, request=request)
        receipt["lines"] = label_lines(db, room=active_room)

        db.execute(
            "UPDATE calls SET billing_evidence=? WHERE source='opencode' AND billing_account IS NULL AND billing_evidence IS NULL",
            (NOT_PERSISTED,),
        )

        try:
            catalog = load_catalog(fetcher=catalog_fetcher)
            seed_prices(db, catalog)
            price_calls(db)
            receipt["prices"] = {"ok": True}
        except CatalogLoadError as error:
            msg = f"{type(error).__name__}: {error}"
            receipt["prices"] = {"ok": False, "error": msg}
            receipt["warnings"].append(msg)

        receipt["quota"] = (sampler or sample)(db)
        update_session_bounds(db)

        def _final_read(_sid, engine, _data):
            if engine == "claude":
                ingest_claude(db, active_room)
            elif engine == "antigravity":
                neon_receipt = ingest_neon(db, active_room)
                if isinstance(neon_receipt, dict):
                    for err in neon_receipt.get("errors") or ():
                        if isinstance(err, dict) and err.get("session_id") == _sid:
                            detail = err.get("error") or str(err)
                            raise RuntimeError(f"neon final read failed for {_sid}: {detail}")
                    if _sid in (neon_receipt.get("unavailable") or ()):
                        raise RuntimeError(f"neon final read unavailable for {_sid}")

        receipt["settlement"] = settle_sessions(db, active_room, until, final_read=_final_read)
    finally:
        if owns_room:
            _close_room(active_room)

    from oc_meter_check import LOOKBACK as METER_LOOKBACK, canonical_gaps_json, inspect_db as inspect_meter_db

    meter_report = inspect_meter_db(
        db,
        since=until - METER_LOOKBACK,
        until=until,
        registry_path=registry_path,
    )
    gaps_json = canonical_gaps_json(meter_report)
    finished_at = time.time()
    receipt["new_calls"] = db.execute("SELECT count(*) FROM calls").fetchone()[0] - before
    receipt["total_calls"] = db.execute("SELECT count(*) FROM calls").fetchone()[0]
    receipt["seconds"] = finished_at - started
    build_id = int(
        db.execute(
            "INSERT INTO builds(started_at,completed_at,since,until,program,receipt) VALUES (?,?,?,?,?,?)",
            (started, finished_at, since, until, program_arg, json.dumps(receipt)),
        ).lastrowid
    )
    meter_row = record_meter_build(
        db,
        build_id=build_id,
        gaps_json=gaps_json,
        finished_at=finished_at,
    )
    receipt["build_id"] = build_id
    receipt["meter_build"] = {
        "build_id": build_id,
        "changed": int(meter_row["changed"]),
        "gaps": len(json.loads(meter_row["gaps_json"])),
        "finished_at": float(finished_at),
    }
    db.execute("UPDATE builds SET receipt=? WHERE id=?", (json.dumps(receipt), build_id))
    state_put(db, BUILD_KEY, max(until, state_get(db, BUILD_KEY, 0)))
    db.commit()

    # Post-commit only: retire closed-day tap files and run O(1) daily fold + incremental_vacuum.
    removed = retire_tap_files(db, tap_path)
    changed_receipt = bool(removed)
    if removed:
        receipt["tap"]["deleted_day_files"] = removed
    horizon = run_daily(db, now=started)
    if horizon is not None:
        receipt["horizon"] = horizon
        changed_receipt = True
    if changed_receipt:
        receipt["seconds"] = time.time() - started
        db.execute(
            "UPDATE builds SET receipt=?,completed_at=? WHERE id=?",
            (json.dumps(receipt), time.time(), build_id),
        )
        db.commit()
    return receipt


BACKUP_NAME = re.compile(r"usage-(\d{4}-\d{2})-\d{2}\.sqlite\.gz")


# @beacon[
#   id=usage-db@backup,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Daily backup: an online, consistent copy through SQLite's backup API (never a raw copy of the live WAL file), gzip-compressed into the Manager Library's usage-db folder; keeps the newest 14 days plus the first copy of each month. The quota readings exist nowhere else, and old calls cannot be rebuilt once their sessions are trimmed.,
# ]
def backup(db, source, dest_dir, keep_days=14):
    import gzip
    import shutil
    started = time.time()
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"usage-{datetime.now().strftime('%Y-%m-%d')}.sqlite.gz"
    snapshot = source.parent / f".usage-backup-{os.getpid()}.sqlite"
    part = target.with_name(target.name + ".part")
    try:
        copy = sqlite3.connect(snapshot)
        try:
            db.backup(copy)
        finally:
            copy.close()
        source_bytes = snapshot.stat().st_size
        with open(snapshot, "rb") as raw, gzip.open(part, "wb", compresslevel=6) as packed:
            shutil.copyfileobj(raw, packed, 1 << 20)
        os.replace(part, target)
    finally:
        snapshot.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
    copies = sorted((p for p in dest_dir.iterdir() if BACKUP_NAME.fullmatch(p.name)), key=lambda p: p.name)
    keep = {p.name for p in copies[-keep_days:]}
    first_of_month = {}
    for p in copies:
        first_of_month.setdefault(BACKUP_NAME.fullmatch(p.name)[1], p.name)
    keep |= set(first_of_month.values())
    removed = [p.name for p in copies if p.name not in keep]
    for name in removed:
        (dest_dir / name).unlink(missing_ok=True)
    return {"ok": True, "path": str(target), "bytes": target.stat().st_size, "source_bytes": source_bytes,
            "kept": len(copies) - len(removed), "removed": removed, "seconds": round(time.time() - started, 1)}


HERE = Path(__file__).resolve().parent
UNIT_DIR = Path("/etc/systemd/system")
SYSTEM_USER = "daniel347x"
SYSTEM_HOME = "/home/daniel347x"
USAGE_DB_UNITS = ("usage-db-sample", "usage-db-build", "usage-db-backup")


def _rate_text(value):
    text = f"{value:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _clock_text(stamp):
    if not isinstance(stamp, (int, float)) or stamp <= 0:
        return "?"
    local = datetime.fromtimestamp(stamp).astimezone()
    return local.strftime("%a %H:%M") if stamp - time.time() < 3 * 86400 else local.strftime("%a %d %b %H:%M")


def render_pace(rows):
    """One display-only line per window/balance from latest provider-reported used_percent and resets_at."""
    lines = []
    for row in rows:
        pace = row.get("pace") if isinstance(row.get("pace"), dict) else {}
        unit = str(row.get("unit") or "percent")
        unit_text = {"percent": "%", "credits": " credits", "usd": "$", "tokens": " tok",
                     "requests": " req"}.get(unit, " " + unit)
        parts = []
        if pace.get("status") == "known":
            line = pace.get("line_per_hour")
            if isinstance(line, (int, float)):
                parts.append(f"line {_rate_text(line)}{unit_text}/h")
            hours_left = pace.get("hours_left")
            if isinstance(hours_left, (int, float)):
                parts.append(f"{_rate_text(hours_left)} h left")
            resets = row.get("resets_at")
            if isinstance(resets, (int, float)):
                parts.append(f"resets {_clock_text(resets)}")
        else:
            parts.append("not known")
        now_value = row.get("used_percent")
        now_text = "not known" if now_value is None else f"{now_value:.4g}%"
        if row.get("kind") == "balance":
            remaining = row.get("remaining")
            now_text = "not known" if remaining is None else f"${remaining:,.2f} left"
        peak = row.get("peak")
        peak_text = ""
        if isinstance(peak, dict) and isinstance(peak.get("multiplier"), (int, float)):
            if peak.get("now") is True:
                peak_text = f"  · ⏰ x{peak['multiplier']:g} peak until {_clock_text(peak.get('next_end'))}"
            elif isinstance(peak.get("next_start"), (int, float)):
                peak_text = f"  · ⏰ x{peak['multiplier']:g} peak from {_clock_text(peak['next_start'])}"
        detail = " · ".join(parts)
        lines.append(f"{row['provider']:<11}{row['account']:>10}  {row['window']:<18}{now_text:>10}  {detail}{peak_text}")
    return "\n".join(lines)


def _resolve_usage_timer_managers(*, registry_path=None) -> dict[str, str]:
    managers: dict[str, str] = {}
    for unit in USAGE_DB_UNITS:
        timer_unit = f"{unit}.timer"
        row = oc_tripwire.check_timer_registry_for_enable(
            timer_unit,
            timer_path=HERE / "systemd" / timer_unit,
            registry_path=registry_path,
        )
        managers[unit] = row["manager"]
    return managers


def _unit_dir_for_manager(manager: str, *, unit_dir=None) -> Path:
    if unit_dir is not None:
        return Path(unit_dir)
    if manager == "system":
        return UNIT_DIR
    if manager == "user":
        return Path.home() / ".config" / "systemd" / "user"
    raise ValueError(f"unsupported systemd manager {manager!r}")


def _systemctl_cmd_for_manager(manager: str, *args: str) -> list[str]:
    if manager == "system":
        return ["sudo", "-n", "systemctl", *args]
    if manager == "user":
        return ["systemctl", "--user", *args]
    raise ValueError(f"unsupported systemd manager {manager!r}")


def render_timer_units(unit, launcher, *, user=SYSTEM_USER, home=SYSTEM_HOME) -> tuple[str, str]:
    """Render static .service and .timer templates for one usage-db unit under the one hung-run rule."""
    if unit not in USAGE_DB_UNITS:
        raise KeyError(unit)
    template_dir = HERE / "systemd"
    service = (
        (template_dir / f"{unit}.service")
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(launcher))
        .replace("@USER@", str(user))
        .replace("@HOME@", str(home))
    )
    timer = (
        (template_dir / f"{unit}.timer")
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(launcher))
        .replace("@USER@", str(user))
        .replace("@HOME@", str(home))
    )
    return service, timer


# @beacon[
#   id=usage-db@timers,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=X-12 installer for usage-db-{sample,build,backup}: validates all three timers against the ONE unit registry (oc_tripwire.check_timer_registry_for_enable), derives system/user manager and default unit dir solely from each registry row, refuses root (os.geteuid() == 0) on system install/uninstall, writes/removes system units via sudo -n tee/chmod 0644/rm -f and invokes sudo -n systemctl (user manager uses user unit dir and systemctl --user without sudo -n), renders from static scripts/systemd/usage-db-*.{service,timer} templates with measured TimeoutStartSec==TimeoutStopSec=3600 s and ExecStopPost=, and checks command return codes.,
# ]
def timers(action, *, unit_dir=None, runner=None, registry_path=None):
    import subprocess
    managers = _resolve_usage_timer_managers(registry_path=registry_path)
    managers_in_order = list(dict.fromkeys(managers[unit] for unit in USAGE_DB_UNITS))
    if action in ("install", "uninstall") and "system" in managers_in_order and os.geteuid() == 0:
        raise RuntimeError(f"run --{action} as the user usage_db runs as (it uses sudo -n itself), not as root")
    launcher = stable_entry("scripts/oc.sh", origin=__file__)
    unit_dirs = {unit: _unit_dir_for_manager(managers[unit], unit_dir=unit_dir) for unit in USAGE_DB_UNITS}
    run = runner or subprocess.run

    def _exec(cmd: list[str], *, input_text: str | None = None):
        done = run(cmd, input=input_text, capture_output=True, text=True)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip() or f"exit {done.returncode}"
            print(f"{' '.join(cmd)}: {detail}", file=sys.stderr)
            return None
        return done

    if action == "install":
        for unit in USAGE_DB_UNITS:
            manager = managers[unit]
            target_dir = unit_dirs[unit]
            service_text, timer_text = render_timer_units(unit, launcher)
            service_file = target_dir / f"{unit}.service"
            timer_file = target_dir / f"{unit}.timer"
            if manager == "system":
                for target, content in ((service_file, service_text), (timer_file, timer_text)):
                    if _exec(["sudo", "-n", "tee", str(target)], input_text=content) is None:
                        return 1
                    if _exec(["sudo", "-n", "chmod", "0644", str(target)]) is None:
                        return 1
            else:
                target_dir.mkdir(parents=True, exist_ok=True)
                service_file.write_text(service_text, encoding="utf-8")
                timer_file.write_text(timer_text, encoding="utf-8")
            if timer_file.exists():
                oc_tripwire.check_timer_registry_for_enable(
                    f"{unit}.timer",
                    manager=manager,
                    timer_path=timer_file,
                    registry_path=registry_path,
                )
        for manager in managers_in_order:
            mgr_names = [f"{unit}.timer" for unit in USAGE_DB_UNITS if managers[unit] == manager]
            for args in (("daemon-reload",), ("enable", "--now", *mgr_names)):
                if _exec(_systemctl_cmd_for_manager(manager, *args)) is None:
                    return 1
    elif action == "uninstall":
        for manager in managers_in_order:
            mgr_units = [unit for unit in USAGE_DB_UNITS if managers[unit] == manager]
            mgr_names = [f"{unit}.timer" for unit in mgr_units]
            if _exec(_systemctl_cmd_for_manager(manager, "disable", "--now", *mgr_names)) is None:
                return 1
            for unit in mgr_units:
                for suffix in ("service", "timer"):
                    target = unit_dirs[unit] / f"{unit}.{suffix}"
                    if manager == "system":
                        if _exec(["sudo", "-n", "rm", "-f", str(target)]) is None:
                            return 1
                    else:
                        target.unlink(missing_ok=True)
            if _exec(_systemctl_cmd_for_manager(manager, "daemon-reload")) is None:
                return 1
        print("removed the usage database timers; the database and its backups stay")
        return 0
    for manager in managers_in_order:
        mgr_names = [f"{unit}.timer" for unit in USAGE_DB_UNITS if managers[unit] == manager]
        done = _exec(_systemctl_cmd_for_manager(manager, "list-timers", "--all", *mgr_names))
        if done is None:
            return 1
        print((done.stdout or done.stderr).strip())
    return 0


# Exit code returned when SQLite rejects a build/query due to SQLITE_BUSY/SQLITE_LOCKED (EX_TEMPFAIL).
EXIT_LOCKED = 75


# @beacon[
#   id=usage-db@main,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=The usage CLI shares one per-ledger lock between builds and applied horizon passes; migrate runs the one-shot usage_db_store.migrate_v8 (the activation step for user_version 8); fixed DEFAULT_DB (tests pass --db), read-only commands open readonly=True with zero DDL, pace uses pure display_pace, committed builds invoke oc_meter_check.after_build(args.db, through=build_id) directly and loudly, and SQLite lock errors return exit 75.,
# ]
def main(argv=None):
    """Dispatch usage ledger commands and invoke oc_meter_check.after_build(db, through=build_id) after committed builds."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("timers", help="the systemd system timers that keep the database filling and backed up")
    group = command.add_mutually_exclusive_group()
    group.add_argument("--install", action="store_true", help="write and start the three timers (safe to rerun)")
    group.add_argument("--uninstall", action="store_true", help="stop and remove them; the data stays")
    command = sub.add_parser("migrate", help="the one-shot migration to the declared schema version (run once at activation)")
    command.add_argument("--db", type=Path, default=argparse.SUPPRESS)
    for name in ("build", "report", "rates", "sample", "query", "backup", "phases", "pace", "speed",
                 "reclass", "import_rows", "lines", "horizon"):
        command = sub.add_parser(name)
        command.add_argument("--db", type=Path, default=argparse.SUPPRESS)
        command.add_argument("--json", action="store_true")
        if name == "lines":
            command.add_argument("--program", help="program AP handle: its lines and kinds")
            command.add_argument("--dry-run", action="store_true", help="compute the labels without storing them")
        if name in ("build", "report", "rates"):
            command.add_argument("--since", default="14d" if name == "rates" else "48h",
                                 help="duration or inclusive ISO timestamp with timezone")
            command.add_argument("--until", help="exclusive ISO timestamp with timezone; default now")
        if name in ("build", "report"):
            command.add_argument("--program", help="program AP handle; build keeps the shared source ledger complete and report filters it")
        if name == "rates":
            command.add_argument("--detail", action="store_true",
                                 help="with --json: the whole usage-db-rates/1 report")
        if name == "pace":
            command.add_argument("--aim", type=float, default=None,
                                 help="optional display target percent in (0, 100]")
        if name == "phases":
            command.add_argument("--since", help="duration or inclusive ISO timestamp; omit to stamp every loaded call")
            command.add_argument("--until", help="exclusive ISO timestamp with timezone; default no upper bound")
        if name == "import_rows":
            command.add_argument("--from", dest="source", type=Path, required=True,
                                 help="the taxonomy database holding session_rows_t3 (read only)")
        if name == "build":
            command.add_argument("--tap", type=Path, default=TAP)
        if name == "horizon":
            command.add_argument("--apply", action="store_true")
        if name == "report":
            for option in ("role", "model", "level", "account", "provider"):
                command.add_argument("--" + option)
            command.add_argument("--hours-per-week", type=float, default=168)
            command.add_argument("--weekly-glm-credits", type=float, default=140000)
            command.add_argument("--summary", action="store_true", help="omit the full matrix in Markdown; JSON always retains it")
            command.add_argument("--output", type=Path)
        if name == "speed":
            command.add_argument("--since", default="14d", help="duration or inclusive ISO timestamp with timezone; the model medians' window")
            command.add_argument("--until", help="exclusive ISO timestamp with timezone; default now")
            command.add_argument("--running", action="store_true", help="every session with a call in the last hour, flagged against its model's window median")
            command.add_argument("--by-hour", action="store_true", help="also split by Eastern-time three-hour block, weekday against weekend")
        if name == "query":
            command.add_argument("sql", nargs="?")
            command.add_argument("--file", type=Path)
        if name == "sample":
            command.add_argument("--import-file", type=Path, help="import an existing usage JSON receipt instead of reading providers")
        if name == "backup":
            command.add_argument("--dest", type=Path, help="backup folder; default the Manager Library's usage-db/")
            command.add_argument("--keep-days", type=int, default=14)
    args = parser.parse_args(argv)
    if args.command == "timers":
        return timers("install" if args.install else "uninstall" if args.uninstall else "status")
    if args.command == "migrate":
        print(json.dumps(migrate_v8(args.db.expanduser()), indent=2))
        return 0
    now = time.time()
    try:
        if args.command == "horizon" and not args.apply:
            from usage_db_horizon import fold
            with connect(args.db, readonly=True) as db:
                print(json.dumps(fold(db), indent=2))
            return 0
        read_only = (
            (args.command in ("report", "rates", "speed", "pace")
             or (args.command == "lines" and args.dry_run))
            and args.db.expanduser().exists()
        )
        with (connect(args.db, readonly=True) if read_only else connect(args.db)) as db:
            if args.command == "horizon":
                from usage_db_horizon import build_lock, fold
                with build_lock(args.db):
                    result = fold(db, apply=True)
                print(json.dumps(result, indent=2))
                return 0 if result["ok"] else 2
            if args.command == "backup":
                dest = args.dest
                if dest is None:
                    from oc_history_settings import load as library_settings
                    dest = Path(library_settings().library_dir) / "usage-db"
                result = backup(db, args.db.expanduser().resolve(), dest, args.keep_days)
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0
            if args.command == "phases":
                from usage_db_phases import stamp_phases
                until = stamp(args.until, now) if args.until else None
                since = stamp(args.since, until or now) if args.since else None
                if since is not None and until is not None and since >= until:
                    parser.error("--since must precede --until")
                active_room = _open_room()
                try:
                    result = stamp_phases(db, since, until, room=active_room)
                finally:
                    _close_room(active_room)
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0
            if args.command == "lines":
                from usage_db_lines import coverage, label_lines, render_coverage
                program = args.program
                if program and re.fullmatch(r"[A-Za-z0-9]{6}", program):
                    program = "[ap:" + program.upper() + "]"
                active_room = _open_room()
                try:
                    receipt = label_lines(db, room=active_room, dry_run=args.dry_run)
                    if not args.dry_run:
                        db.commit()
                    result = coverage(db, program, room=active_room)
                finally:
                    _close_room(active_room)
                print(json.dumps({"receipt": receipt, "coverage": result}, indent=2, ensure_ascii=False)
                      if args.json else render_coverage(result, receipt), end="" if not args.json else "\n")
                return 0
            if args.command == "import_rows":
                from usage_db_turns import import_read_rows
                result = import_read_rows(db, args.source)
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0
            if args.command == "reclass":
                from usage_db_turns import reclass, tool_classes
                result = {"rules": tool_classes().version, "reclassed": reclass(db)}
                db.commit()
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0
            if args.command == "pace":
                from usage_db_quota import display_pace
                if args.aim is not None and not 0 < args.aim <= 100:
                    parser.error("--aim is a percent between 0 and 100")
                rows = display_pace(db, aim=args.aim)
                if args.json:
                    print(json.dumps(rows, indent=2, ensure_ascii=False))
                else:
                    print(render_pace(rows))
                return 0
            if args.command == "build":
                until = stamp(args.until, now) if args.until else now
                since = stamp(args.since, until)
                if since >= until:
                    parser.error("--since must precede --until")
                from usage_db_horizon import build_lock
                with build_lock(args.db):
                    result = build(db, args, since, until)
                from oc_meter_check import after_build
                result["meter_check"] = after_build(args.db, through=result["build_id"])
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0 if result.get("quota", {}).get("ok") else 2
            if args.command == "sample":
                from usage_db_quota import import_reading, sample
                result = (
                    import_reading(db, json.loads(args.import_file.read_text(encoding="utf-8")), str(args.import_file))
                    if args.import_file
                    else sample(db)
                )
                db.commit()
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0 if not isinstance(result, dict) or result.get("ok") else 2
            if args.command == "query":
                sql = args.file.read_text(encoding="utf-8") if args.file else args.sql
                if not sql:
                    parser.error("query needs SQL or --file")
                cursor = db.execute(sql)
                rows = [dict(r) for r in cursor] if cursor.description else [{"affected_rows": cursor.rowcount}]
                db.commit()
                print(json.dumps(rows, indent=2, ensure_ascii=False))
                return 0
            if args.command in ("rates", "speed"):
                until = stamp(args.until, now) if args.until else now
                since = stamp(args.since, until)
                if since >= until:
                    parser.error("--since must precede --until")
                if args.command == "speed":
                    report = make_speed_report(db, since, until, by_hour=args.by_hour, running=args.running)
                    print(json.dumps(report, indent=2, ensure_ascii=False) + "\n" if args.json else render_speed(report), end="")
                else:
                    rate_report = make_rates(db, since, until)
                    text = (json.dumps(rate_report if args.detail else rate_report["rates"], indent=2,
                                       ensure_ascii=False) + "\n" if args.json else render_rates(rate_report))
                    print(text, end="")
                return 0
            until = stamp(args.until, now) if args.until else now
            since = stamp(args.since, until)
            if since >= until or args.hours_per_week <= 0:
                parser.error("Use an increasing window and positive --hours-per-week")
            program = args.program
            if program and re.fullmatch(r"[A-Za-z0-9]{6}", program):
                program = "[ap:" + program.upper() + "]"
            report = make_report(
                db, since, until, hours=args.hours_per_week, weekly_credits=args.weekly_glm_credits,
                program=program, role=args.role, model=args.model, level=args.level,
                account=args.account, provider=args.provider,
            )
            text = json.dumps(report, indent=2, ensure_ascii=False) + "\n" if args.json else render(report, not args.summary)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(text, encoding="utf-8")
            else:
                print(text, end="")
            return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        from sqlite_errors import is_sqlite_locked
        print(f"usage_db: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_LOCKED if is_sqlite_locked(error) else 1


if __name__ == "__main__":
    raise SystemExit(main())
