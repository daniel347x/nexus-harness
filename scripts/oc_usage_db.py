#!/usr/bin/env python3
"""Permanent per-response usage ledger, separate from the existing quota command.

    oc.sh usage_db build --since 48h
    oc.sh usage_db report --since 48h --program '[ap:ZN65YR]'
    oc.sh usage_db report --role implementer --model glm --hours-per-week 40
    oc.sh usage_db pace [--aim PERCENT]         # shared landing aim, burn, projection and peak clock per window
    oc.sh usage_db speed --since 14d                   # tokens a second by model and context band
    oc.sh usage_db speed --running                     # last-hour seats, flagged against their model's median
    oc.sh usage_db rates --since 14d --json
    oc.sh usage_db sample
    oc.sh usage_db query 'SELECT * FROM calls LIMIT 5'
    oc.sh usage_db backup                      # one compressed copy into the Manager Library
    oc.sh usage_db retire_tap                  # activation: retire the single tap after old proxy writers drain
    oc.sh usage_db horizon [--apply]            # daily detail fold; a plan unless --apply is given
    oc.sh usage_db phases                      # stamp phase and activity on every loaded call
    oc.sh usage_db lines [--program '[ap:X]']  # relabel every session's program shape, line, kind and component
    oc.sh usage_db backfill                  # once: turns and tool calls of past sessions (minutes; run it in the background)
    oc.sh usage_db reclass                     # re-class every stored tool call under the current tool-time rules
    oc.sh usage_db import_rows --from PATH     # once: the taxonomy's read rows (session_rows_t3) beside the stamps
    oc.sh usage_db timers --install            # every-5-min sample, every-15-min build, daily backup

Build, sample, backup and phases are quiet on success; --json prints the compact receipt.
Report, speed, rates and query print requested data. Source databases and native transcripts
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

from usage_db_store import (DEFAULT_DB, connect, fold_skip_counts, migrate_v6, state_get, state_put,
                            update_session_bounds)
from usage_db_login import BUILD_KEY
from usage_db_sources import (OC_DB, HOST_DB, TAP, NOT_PERSISTED, open_source, classify_sessions,
                              ingest_opencode, ingest_tap, retire_tap_files, retire_legacy_tap)
from usage_db_refusals import GUARD_JOURNAL, PROXY_LOG, ingest_refusals
from usage_db_prices import seed_prices, price_calls
from usage_db_neon import ingest_neon
from usage_db_report import make_rates, make_report, make_speed_report, render, render_rates, render_speed
from published_source import stable_entry


def stamp(value, now):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smhdw])", value)
    if match:
        return now - float(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[match[2]]
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("Timestamps need a timezone")
    return at.timestamp()


# @beacon[
#   id=usage-db@build,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=The ledger's one build applies the atomic v6 migration first, then loads a gap-complete interval under its CLI lock, preserves folded prefixes and records skips. Single-account pools are labelled from the one provider table, committed offsets authorize seven-day tap deletion, and the final daily horizon step folds sessions atomically and waits for the App's reader commit only on its first live pass.,
# ]
def build(db, args, since, until):
    """Build telemetry and its writer skip receipt, then publish the existing evidence cutoff in one commit."""
    from claude_headless.call_timing import TIMING_DIR
    from oc_claude_usage import read_host
    from usage_db_claude import ingest_claude
    from usage_db_lines import label_lines
    from usage_db_phases import stamp_phases
    from usage_db_quota import import_history, sample
    from usage_db_turns import ingest_turns, reclass
    migrate_v6(db)          # the additive v6 schema and its one-time backfill, atomic, before any row lands
    started = time.time()
    skipped_before = fold_skip_counts(db)
    requested_since = since
    last = db.execute("SELECT MAX(until) FROM builds WHERE completed_at IS NOT NULL AND until<=?", (until,)).fetchone()[0]
    if last is not None:
        since = min(since, last)
    receipt = {"since": since, "until": until, "program": args.program, "warnings": []}
    if since != requested_since:
        receipt["requested_since"] = requested_since
    before = db.execute("SELECT count(*) FROM calls").fetchone()[0]
    records = read_host(args.host_db, since=since)
    with open_source(args.opencode_db) as source:
        receipt["opencode"] = ingest_opencode(db, source, since, until)
        receipt["claude"] = ingest_claude(db, args.projects_root, records, since, until,
                                          Path(args.host_db).parent / TIMING_DIR)
        receipt["neon"], native_sessions = ingest_neon(db, args.host_db, since, until)
        receipt["classification"] = classify_sessions(db, source, records, native_sessions)
        # Turns and tool calls of every session whose live source changed (usage_db_turns); never fatal.
        try:
            receipt["turns"] = ingest_turns(db, source, records, args.projects_root, args.host_db, since, until)
            # After a rules swap (usage_db_turns.TT_VERSION), stored rows move to it a bounded batch per build.
            reclassed = reclass(db, limit=20000)
            if reclassed:
                receipt["turns"]["reclassed"] = reclassed
        except Exception as error:  # noqa: BLE001 - the calls above are the ledger's core; these rows wait a build
            from sqlite_errors import is_sqlite_locked
            entry = {"failure": f"{type(error).__name__}: {error}"[:300]}
            if is_sqlite_locked(error):
                entry["failure_code"] = "sqlite_locked"
            receipt["turns"] = entry
    receipt["tap"] = ingest_tap(db, args.tap, since, until)
    receipt["refusals"] = ingest_refusals(db, args.proxy_log, args.guard_journal, args.opencode_db, since, until)
    receipt["phases"] = stamp_phases(db, since, until, args.opencode_db, args.host_db)
    # Single subscription routes identify their pool, from the one provider table (never a provider list here).
    from allocator_providers import normalize_billing_account, single_account_map
    for plan_provider, default_account in single_account_map().items():
        plan_billing_provider, plan_label, plan_kind = normalize_billing_account(plan_provider, default_account)
        db.execute(
            "UPDATE calls SET billing_account=?,billing_provider=?,billing_account_label=?,billing_account_kind=?,"
            "billing_evidence='Single Coding Plan provider route' WHERE provider=? AND billing_account IS NULL",
            (plan_label, plan_billing_provider, plan_label, plan_kind, plan_provider))
    db.execute("UPDATE calls SET billing_evidence=? WHERE source='opencode' AND billing_account IS NULL AND billing_evidence IS NULL",
               (NOT_PERSISTED,))
    update_session_bounds(db)
    # Each session's program shape, line, kind and component, derived from the rows above; the next build relabels.
    try:
        receipt["lines"] = label_lines(db)
    except Exception as error:  # noqa: BLE001 - derived labels never fail the ledger's own load
        receipt["lines"] = {"failure": f"{type(error).__name__}: {error}"[:300]}
    seed_prices(db)
    price_calls(db)
    receipt["history"] = import_history(db)
    receipt["quota"] = sample(db)
    receipt["new_calls"] = db.execute("SELECT count(*) FROM calls").fetchone()[0] - before
    receipt["total_calls"] = db.execute("SELECT count(*) FROM calls").fetchone()[0]
    receipt["skipped_folded_rows"] = dict(fold_skip_counts(db) - skipped_before)
    receipt["seconds"] = time.time() - started
    build_id = db.execute("INSERT INTO builds(started_at,completed_at,since,until,program,receipt) VALUES (?,?,?,?,?,?)",
                          (started, time.time(), since, until, args.program, json.dumps(receipt))).lastrowid
    state_put(db, BUILD_KEY, max(until, state_get(db, BUILD_KEY, 0)))
    db.commit()
    # Only a committed ingest can authorize deleting its source bytes.
    removed = retire_tap_files(db, args.tap)
    changed_receipt = bool(removed)
    if removed:
        receipt["tap"]["deleted_day_files"] = removed
    from usage_db_horizon import run_daily
    horizon = run_daily(db, now=started)
    if horizon is not None:
        receipt["horizon"] = horizon
        changed_receipt = True
    if changed_receipt:
        receipt["seconds"] = time.time() - started
        db.execute("UPDATE builds SET receipt=?,completed_at=? WHERE id=?",
                   (json.dumps(receipt), time.time(), build_id))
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


UNIT_DIR = Path("/etc/systemd/system")
SYSTEM_USER = "daniel347x"
SYSTEM_HOME = "/home/daniel347x"
HUNG_RUN_ATTRIBUTION = "Dan [ap:ERSQ0A]; Manager-Session-417 M-6065/M-6069; Desk D-460/D-481/D-504"


def _rate_text(value):
    text = f"{value:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _clock_text(stamp):
    if not isinstance(stamp, (int, float)) or stamp <= 0:
        return "?"
    local = datetime.fromtimestamp(stamp).astimezone()
    return local.strftime("%a %H:%M") if stamp - time.time() < 3 * 86400 else local.strftime("%a %d %b %H:%M")


def render_pace(rows):
    """One line per window and balance: identity, now, line, burn, projection, state, peak clock."""
    lines = []
    for row in rows:
        pace = row.get("pace") if isinstance(row.get("pace"), dict) else {}
        unit = str(row.get("unit") or "percent")
        unit_text = {"percent": "", "credits": " credits", "usd": "$", "tokens": " tok",
                     "requests": " req"}.get(unit, " " + unit)
        parts = []
        line = pace.get("line_per_hour")
        if isinstance(line, (int, float)):
            parts.append(f"line {_rate_text(line)}{unit_text}/h")
        if row.get("kind") == "balance":
            burns = pace.get("burn_per_day") or {}
            for key, label in (("d1", "1 d"), ("d7", "7 d")):
                burn = burns.get(key)
                if isinstance(burn, dict) and isinstance(burn.get("rate"), (int, float)):
                    parts.append(f"burn ${abs(burn['rate']):,.2f}/day ({label})" +
                                 ("" if burn["rate"] >= 0 else " (net top-up)"))
        else:
            burns = pace.get("burn_per_hour") or {}
            burn = burns.get("h24") or burns.get("h6") or burns.get("h1")
            if isinstance(burn, dict) and isinstance(burn.get("rate"), (int, float)):
                parts.append(f"burn {_rate_text(burn['rate'])}{unit_text}/h ({_rate_text(burn['measured_over_hours'])} h)")
        projections = pace.get("projected_percent_at_reset") or {}
        projection = next((projections[key] for key in ("h24", "h6", "h1")
                           if isinstance(projections.get(key), (int, float))), None)
        if projection is not None:
            parts.append(f"lands near {projection:.0f}%")
        now_value = row.get("used_percent")
        now_text = "?" if now_value is None else f"{now_value:.4g}%"
        if row.get("kind") == "balance":
            remaining = row.get("remaining")
            now_text = "?" if remaining is None else f"${remaining:,.2f} left"
        peak = row.get("peak")
        peak_text = ""
        if isinstance(peak, dict) and isinstance(peak.get("multiplier"), (int, float)):
            if peak.get("now") is True:
                peak_text = f"  · ⏰ x{peak['multiplier']:g} peak until {_clock_text(peak.get('next_end'))}"
            elif isinstance(peak.get("next_start"), (int, float)):
                peak_text = f"  · ⏰ x{peak['multiplier']:g} peak from {_clock_text(peak['next_start'])}"
        estimated = "  · estimated" if pace.get("estimated") else ""
        detail = " · ".join(parts) if parts else "no pace yet"
        lines.append(f"{row['provider']:<11}{row['account']:>10}  {row['window']:<18}{now_text:>10}  {detail}{peak_text}{estimated}")
    return "\n".join(lines)


TIMERS = {  # unit: (what it does, oc.sh arguments, [Timer] lines, hung-run literal seconds, measurement basis)
    "usage-db-sample": (
        "one quota reading of every subscription",
        "usage_db sample",
        "OnBootSec=3min\nOnUnitActiveSec=5min\nAccuracySec=30s",
        3600,
        "measured 2026-12-15 from systemd user journal 2026-12-11T00:58:21Z..2026-12-15T11:09:42Z "
        "(0 system runs; 1204 healthy user runs 2026-12-11T01:01:56Z..2026-12-15T11:07:57Z, "
        "longest 84.471 s at 2026-12-11T19:40:49Z inv 98c453a7493f; max(3600, ceil(2 * 84.471)) = 3600 s)",
    ),
    "usage-db-build": (
        "load new model calls from every session",
        "usage_db build --since 2h",
        "OnBootSec=5min\nOnUnitActiveSec=15min\nAccuracySec=1min",
        3600,
        "measured 2026-12-15 from systemd user journal 2026-12-11T00:58:21Z..2026-12-15T11:09:42Z "
        "(0 system runs; 407 healthy user runs 2026-12-11T01:09:01Z..2026-12-15T10:56:33Z, "
        "longest 169.103 s at 2026-12-11T20:10:04Z inv 7f7cdfa81438; max(3600, ceil(2 * 169.103)) = 3600 s)",
    ),
    "usage-db-backup": (
        "daily compressed backup into the Manager Library",
        "usage_db backup",
        "OnCalendar=*-*-* 04:30:00\nPersistent=true\nAccuracySec=5min",
        3600,
        "measured 2026-12-15 from systemd user journal 2026-12-11T00:58:21Z..2026-12-15T11:09:42Z "
        "(0 system runs; 5 healthy user runs 2026-12-11T09:30:01Z..2026-12-15T09:30:53Z, "
        "longest 54.072 s at 2026-12-12T09:30:02Z inv 5fd99faa4231; max(3600, ceil(2 * 54.072)) = 3600 s)",
    ),
}


def render_timer_units(unit, launcher, *, user=SYSTEM_USER, home=SYSTEM_HOME) -> tuple[str, str]:
    """Render system .service and .timer unit text for one TIMERS entry under the one hung-run rule."""
    what, command, schedule, limit_s, basis = TIMERS[unit]
    service = (
        f"[Unit]\n"
        f"Description=Usage database: {what} (opencode-companion)\n"
        f"After=local-fs.target\n\n"
        f"[Service]\n"
        f"Type=oneshot\n"
        f"User={user}\n"
        f"Group={user}\n"
        f"Environment=HOME={home}\n"
        f"Environment=PYTHONDONTWRITEBYTECODE=1\n"
        f"ExecStart=/bin/bash {launcher} {command}\n"
        f"ExecStopPost=/bin/bash {launcher} engine stopped\n"
        f"# Hung-run limit: {basis}.\n"
        f"# Approval: {HUNG_RUN_ATTRIBUTION}.\n"
        f"TimeoutStartSec={limit_s}\n"
        f"TimeoutStopSec={limit_s}\n"
    )
    timer = (
        f"[Unit]\n"
        f"Description=Usage database: {what}\n\n"
        f"[Timer]\n"
        f"{schedule}\n\n"
        f"[Install]\n"
        f"WantedBy=timers.target\n"
    )
    return service, timer


# @beacon[
#   id=usage-db@timers,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Installs, removes or shows the three systemd system timers (User=daniel347x, ExecStopPost= engine stopped, measured TimeoutStartSec==TimeoutStopSec >= 3600 s) that keep the usage database filling and backed up: quota reading every 5 min, call load every 15 min, backup daily at 04:30.,
# ]
def timers(action, *, unit_dir=UNIT_DIR, runner=None):
    import subprocess
    launcher = stable_entry("scripts/oc.sh", origin=__file__)
    names = [f"{unit}.timer" for unit in TIMERS]
    target_dir = Path(unit_dir)
    run = runner or (lambda *cmd: subprocess.run(["systemctl", *cmd], capture_output=True, text=True))
    if action == "install":
        target_dir.mkdir(parents=True, exist_ok=True)
        for unit in TIMERS:
            service_text, timer_text = render_timer_units(unit, launcher)
            (target_dir / f"{unit}.service").write_text(service_text, encoding="utf-8")
            (target_dir / f"{unit}.timer").write_text(timer_text, encoding="utf-8")
        for cmd in (["daemon-reload"], ["enable", "--now", *names]):
            done = run(*cmd)
            if done.returncode != 0:
                print((done.stdout + done.stderr).strip(), file=sys.stderr)
                return 1
    elif action == "uninstall":
        run("disable", "--now", *names)
        for unit in TIMERS:
            for suffix in ("service", "timer"):
                (target_dir / f"{unit}.{suffix}").unlink(missing_ok=True)
        run("daemon-reload")
        print("removed the usage database timers; the database and its backups stay")
        return 0
    done = run("list-timers", "--all", *names)
    print((done.stdout or done.stderr).strip())
    return 0


# Exit code returned when SQLite rejects a build/query due to SQLITE_BUSY/SQLITE_LOCKED (EX_TEMPFAIL).
EXIT_LOCKED = 75


# @beacon[
#   id=usage-db@main,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=The usage CLI shares one per-ledger lock between builds and applied horizon passes; horizon defaults to a read-only plan and report/rates/speed/pace (with lines --dry-run) open through the read-only seam that runs no DDL or migration, while query and other write commands open writable. Reclass reports the loaded TOML rules_version, retire_tap is explicit activation, committed builds keep the nonfatal meter coverage alert, and SQLite lock errors keep exit 75.,
# ]
def main(argv=None):
    """Dispatch ledger commands, report the loaded taxonomy on reclass, and check coverage after committed builds."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("OC_USAGE_DB", DEFAULT_DB)))
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("timers", help="the systemd system timers that keep the database filling and backed up")
    group = command.add_mutually_exclusive_group()
    group.add_argument("--install", action="store_true", help="write and start the three timers (safe to rerun)")
    group.add_argument("--uninstall", action="store_true", help="stop and remove them; the data stays")
    for name in ("build", "report", "rates", "sample", "query", "backup", "phases", "pace", "speed", "backfill",
                 "reclass", "import_rows", "lines", "retire_tap", "horizon"):
        command = sub.add_parser(name)
        command.add_argument("--db", type=Path, default=argparse.SUPPRESS)
        command.add_argument("--json", action="store_true")
        if name == "lines":
            command.add_argument("--program", help="program AP handle: its lines, kinds and components")
            command.add_argument("--dry-run", action="store_true", help="compute the labels without storing them")
        if name in ("build", "report", "rates"):
            command.add_argument("--since", default="14d" if name == "rates" else "48h",
                                 help="duration or inclusive ISO timestamp with timezone")
            command.add_argument("--until", help="exclusive ISO timestamp with timezone; default now")
        if name in ("build", "report"):
            command.add_argument("--program", help="program AP handle; build keeps the shared source ledger complete and report filters it")
        if name == "rates":
            command.add_argument("--detail", action="store_true",
                                 help="with --json: the whole usage-db-rates/1 report (rows with sessions and seat "
                                      "hours, the solver list, coverage), which oc.sh allocator pools reads")
        if name == "pace":
            from usage_db_quota import PACE_AIM_DEFAULT
            command.add_argument("--aim", type=float, default=PACE_AIM_DEFAULT,
                                 help=f"the percent of each allotment the window should land on "
                                      f"(default {PACE_AIM_DEFAULT:g})")
        if name == "phases":
            command.add_argument("--since", help="duration or inclusive ISO timestamp; omit to stamp every loaded call")
            command.add_argument("--until", help="exclusive ISO timestamp with timezone; default no upper bound")
        if name in ("build", "backfill"):
            command.add_argument("--opencode-db", type=Path, default=OC_DB)
            command.add_argument("--host-db", type=Path, default=HOST_DB)
            command.add_argument("--projects-root", type=Path, default=Path.home() / ".claude/projects")
        if name == "import_rows":
            command.add_argument("--from", dest="source", type=Path, required=True,
                                 help="the taxonomy database holding session_rows_t3 (read only)")
        if name == "backfill":
            command.add_argument("--originals", type=Path, help="full originals folder; default History's originals_dir")
            command.add_argument("--archive", type=Path, help="History archive; default History's archive_path")
            command.add_argument("--no-history", action="store_true", help="skip the full originals and History")
        if name == "build":
            command.add_argument("--tap", type=Path, default=TAP)
            command.add_argument("--proxy-log", type=Path, default=PROXY_LOG,
                                 help="the payload proxy's request log (requests.jsonl and its rotation)")
            command.add_argument("--guard-journal", type=Path, default=GUARD_JOURNAL,
                                  help="oc_seat's Claude quota-guard refusal journal (seat-refusals.jsonl)")
        if name == "retire_tap":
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
    now = time.time()
    try:
        if args.command == "horizon" and not args.apply:
            from usage_db_horizon import fold
            with connect(args.db, readonly=True) as db:
                print(json.dumps(fold(db), indent=2))
            return 0
        # A read-only command opens the ledger through the read-only seam: no DDL, no migration, safe on a 0444 file.
        read_only = ((args.command in ("report", "rates", "speed", "pace")
                      or (args.command == "lines" and args.dry_run))
                     and args.db.expanduser().exists())   # a missing ledger is still created, as before
        with (connect(args.db, readonly=True) if read_only else connect(args.db)) as db:
            if args.command == "horizon":
                from usage_db_horizon import build_lock, fold
                with build_lock(args.db):
                    result = fold(db, apply=True)
                print(json.dumps(result, indent=2))
                return 0 if result["ok"] else 2
            if args.command == "retire_tap":
                result = retire_legacy_tap(db, args.tap)
                print(json.dumps(result, indent=2) if args.json else
                      ("Retired the single tap file" if result["retired"] else result["reason"]))
                return 0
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
                result = stamp_phases(db, since, until)
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0
            if args.command == "lines":
                from usage_db_lines import coverage, label_lines, render_coverage
                program = args.program
                if program and re.fullmatch(r"[A-Za-z0-9]{6}", program):
                    program = "[ap:" + program.upper() + "]"
                receipt = label_lines(db, dry_run=args.dry_run)
                db.commit()
                result = coverage(db, program)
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
            if args.command == "backfill":
                from oc_claude_usage import read_host
                from usage_db_turns import backfill_turns
                originals = archive = None
                if not args.no_history:
                    from oc_history_settings import load as history_settings
                    settings = history_settings()
                    originals = args.originals or Path(settings.originals_dir)
                    archive = args.archive or Path(settings.archive_path)
                records = read_host(args.host_db) if args.host_db.exists() else {}
                source = open_source(args.opencode_db) if args.opencode_db.exists() else None
                try:
                    result = backfill_turns(db, source, records, args.projects_root, args.host_db,
                                            originals_dir=originals, archive_path=archive)
                finally:
                    if source is not None:
                        source.close()
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0
            if args.command == "pace":
                from usage_db_quota import pace_report
                if not 0 < args.aim <= 100:
                    parser.error("--aim is a percent between 0 and 100")
                rows = pace_report(db, aim=args.aim)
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
                result["meter_check"] = after_build(args.db)
                if args.json:
                    print(json.dumps(result, indent=2))
                return 0 if result.get("quota", {}).get("ok") else 2
            if args.command == "sample":
                from usage_db_quota import import_reading, sample
                result = (import_reading(db, json.loads(args.import_file.read_text(encoding="utf-8")), str(args.import_file))
                          if args.import_file else sample(db))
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
            report = make_report(db, since, until, hours=args.hours_per_week, weekly_credits=args.weekly_glm_credits,
                                 program=program, role=args.role, model=args.model, level=args.level, account=args.account, provider=args.provider)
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
