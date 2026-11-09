#!/usr/bin/env python3
"""Permanent per-response usage ledger, separate from the existing quota command.

    oc.sh usage_db build --since 48h
    oc.sh usage_db report --since 48h --program '[ap:ZN65YR]'
    oc.sh usage_db report --role implementer --model glm --hours-per-week 40
    oc.sh usage_db sample
    oc.sh usage_db query 'SELECT * FROM calls LIMIT 5'

Build is quiet on success; --json prints its compact receipt. Report and query
print requested data. Source databases and native transcripts are read-only.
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

from usage_db_store import DEFAULT_DB, connect, update_session_bounds
from usage_db_sources import OC_DB, HOST_DB, TAP, open_source, classify_sessions, ingest_opencode, ingest_tap
from usage_db_prices import seed_prices, price_calls
from usage_db_report import make_report, render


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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Incrementally loads native OpenCode and deduplicated Claude responses into the independent ledger, enriches GPT tiers, prices GLM and records a quota snapshot on every successful build.,
# ]
def build(db, args, since, until):
    from oc_claude_usage import read_host
    from usage_db_claude import ingest_claude
    from usage_db_quota import import_history, sample
    started = time.time()
    receipt = {"since": since, "until": until, "program": args.program, "warnings": []}
    before = db.execute("SELECT count(*) FROM calls").fetchone()[0]
    records = read_host(args.host_db)
    with open_source(args.opencode_db) as source:
        receipt["opencode"] = ingest_opencode(db, source, since, until)
        receipt["claude"] = ingest_claude(db, args.projects_root, records, since, until)
        receipt["classification"] = classify_sessions(db, source, records)
    receipt["tap"] = ingest_tap(db, args.tap, since, until)
    # Single subscription routes identify their pool, unlike OpenAI/xAI's
    # credential-dependent routes. Never infer a historical account from now.
    db.execute("UPDATE calls SET billing_account='main',billing_evidence='Single Coding Plan provider route' WHERE provider IN ('zai-coding-plan','kimi-code-plan-global') AND billing_account IS NULL")
    update_session_bounds(db)
    seed_prices(db)
    price_calls(db)
    receipt["history"] = import_history(db)
    receipt["quota"] = sample(db)
    receipt["new_calls"] = db.execute("SELECT count(*) FROM calls").fetchone()[0] - before
    receipt["total_calls"] = db.execute("SELECT count(*) FROM calls").fetchone()[0]
    receipt["seconds"] = time.time() - started
    db.execute("INSERT INTO builds(started_at,completed_at,since,until,program,receipt) VALUES (?,?,?,?,?,?)",
               (started, time.time(), since, until, args.program, json.dumps(receipt)))
    db.commit()
    return receipt


# @beacon[
#   id=usage-db@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The oc.sh usage_db build, sample, report and SQL query surface; keeps the ledger outside git and exposes filters and reusable budgeting statistics without model calls or runtime changes.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("OC_USAGE_DB", DEFAULT_DB)))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "report", "sample", "query"):
        command = sub.add_parser(name)
        command.add_argument("--db", type=Path, default=argparse.SUPPRESS)
        command.add_argument("--json", action="store_true")
        if name in ("build", "report"):
            command.add_argument("--since", default="48h", help="duration or inclusive ISO timestamp with timezone")
            command.add_argument("--until", help="exclusive ISO timestamp with timezone; default now")
            command.add_argument("--program", help="program AP handle; build keeps the shared source ledger complete and report filters it")
        if name == "build":
            command.add_argument("--opencode-db", type=Path, default=OC_DB)
            command.add_argument("--host-db", type=Path, default=HOST_DB)
            command.add_argument("--projects-root", type=Path, default=Path.home() / ".claude/projects")
            command.add_argument("--tap", type=Path, default=TAP)
        if name == "report":
            for option in ("role", "model", "level", "account", "provider"):
                command.add_argument("--" + option)
            command.add_argument("--hours-per-week", type=float, default=168)
            command.add_argument("--weekly-glm-credits", type=float, default=140000)
            command.add_argument("--summary", action="store_true", help="omit the full matrix in Markdown; JSON always retains it")
            command.add_argument("--output", type=Path)
        if name == "query":
            command.add_argument("sql", nargs="?")
            command.add_argument("--file", type=Path)
        if name == "sample":
            command.add_argument("--import-file", type=Path, help="import an existing usage JSON receipt instead of reading providers")
    args = parser.parse_args(argv)
    now = time.time()
    try:
        with connect(args.db) as db:
            if args.command == "build":
                until = stamp(args.until, now) if args.until else now
                since = stamp(args.since, until)
                if since >= until:
                    parser.error("--since must precede --until")
                result = build(db, args, since, until)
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
        print(f"usage_db: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
