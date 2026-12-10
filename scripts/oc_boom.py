"""``oc.sh boom`` — the W4-C cutover migrator and off-keeper reclaim CLI.

``scripts/oc.sh`` auto-dispatches ``oc.sh boom …`` to this file by name (``oc.sh:92–101``), so no ``oc.sh`` edit is
needed.  ``migrate`` runs the one crash-safe legacy-JSON → ``prog_boom_*`` cutover (or, with ``--dry-run``, a strictly
read-only plan over ``Store.reader()``); ``reclaim`` runs ``Boom.reclaim_step`` off the keeper, fsyncing permanent
question history before it removes anything.  Exit codes: ``0`` success, ``1`` error, ``75`` when Boom is unmigrated
on reclaim.  Every failure prints a JSON envelope under ``--json`` and a plain line on stderr otherwise.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from engine.prog.boom import Boom, BoomError, BoomNotMigrated
from engine.store import Store, StoreError, default_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oc.sh boom", description="Boom's SQLite cutover and off-keeper reclaim.")
    commands = parser.add_subparsers(dest="command", required=True)

    migrate = commands.add_parser("migrate", help="cut legacy entry.json/run.json/program.json over to prog_boom_*")
    migrate.add_argument("--drain", type=float, default=180.0,
                         help="seconds to wait for legacy run-*.lock owners (default 180)")
    migrate.add_argument("--dry-run", action="store_true", help="read and report the plan; zero writes of any kind")
    migrate.add_argument("--root", type=Path, default=None, help="the view-summaries/v2 root (default: oc_view_cache.ROOT)")
    migrate.add_argument("--scratch", type=Path, default=None, help="the boom-research root (default: oc_view_cache.SCRATCH)")
    migrate.add_argument("--json", action="store_true", help="print one JSON object")

    reclaim = commands.add_parser("reclaim", help="fsync permanent questions first, then reclaim idle Boom blobs")
    reclaim.add_argument("--limit", type=int, default=32, help="how many queued paths to examine (default 32)")
    reclaim.add_argument("--budget-s", type=float, default=10.0, help="wall-clock budget in seconds (default 10)")
    reclaim.add_argument("--root", type=Path, default=None, help="the confined view-summaries/v2 root")
    reclaim.add_argument("--scratch", type=Path, default=None, help="the confined boom-research root")
    reclaim.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


def _emit(args, payload: dict, text: str) -> None:
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(text)


def _fail(args, error: BaseException, code: str) -> int:
    if args.json:
        print(json.dumps({"ok": False, "code": code, "error": str(error)}, ensure_ascii=False, sort_keys=True))
    else:
        print(f"oc.sh boom: {error}", file=sys.stderr)
    return 1


def _dry_run_store() -> Store:
    """A read-only view of the live store, or an in-memory stand-in when the store file does not exist yet."""
    path = default_path()
    if path.exists():
        return Store.reader(path)
    store = Store.memory()
    Boom.ensure(store)
    return store


def _migrate(args) -> int:
    from engine.prog.boom_migrate import apply_migration, plan_summary
    try:
        store = _dry_run_store() if args.dry_run else Store.open()
        with store:
            result = apply_migration(store, root=args.root, scratch=args.scratch,
                                     drain_s=args.drain, dry_run=args.dry_run)
    except (BoomError, StoreError, OSError, ValueError) as error:
        return _fail(args, error, "boom_migrate_failed")
    if args.dry_run:
        payload = {"ok": True, "dry_run": True, **plan_summary(result)}
        counts = payload["counts"]
        _emit(args, payload,
              f"boom migrate --dry-run: {counts['programs']} program(s), {counts['runs']} run(s), "
              f"{counts['accounts']} account(s), {counts['bodies']} body/… {counts['cuts']} cut blob(s), "
              f"{counts['questions']} question record(s), {counts['legacy_files']} legacy file(s) to archive "
              f"(already migrated: {payload['already_migrated']})")
        return 0
    payload = {"ok": True, **{key: value for key, value in result.items() if key != "plan"}}
    counts = payload.get("counts") or {}
    if payload.get("already_migrated"):
        _emit(args, payload, f"boom migrate: already migrated; archived {payload.get('archived', 0)} legacy file(s)")
    else:
        _emit(args, payload,
              f"boom migrate: {counts.get('programs', 0)} program(s), {counts.get('runs', 0)} run(s), "
              f"{counts.get('accounts', 0)} account(s) committed in one transaction; "
              f"archived {payload.get('archived', 0)} legacy file(s)")
    return 0


def _reclaim(args) -> int:
    try:
        with Store.open() as store:
            result = Boom(store).reclaim_step(limit=args.limit, budget_s=args.budget_s,
                                              root=args.root, scratch=args.scratch)
    except BoomNotMigrated as error:
        payload = {"ok": False, "code": "boom_migration_pending", "error": str(error)}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        else:
            print(f"oc.sh boom: Boom migration pending: {error}", file=sys.stderr)
        return 75
    except (BoomError, StoreError, OSError, ValueError) as error:
        return _fail(args, error, "boom_reclaim_failed")
    _emit(args, result,
          f"boom reclaim: {result.get('reclaimed', 0)} reclaimed, {result.get('refused', 0)} refused, "
          f"{len(result.get('errors') or [])} error(s)")
    return 0 if result.get("ok") else 1


# @beacon[
#   id=oc-boom@main,
#   slice_labels=opc-boom,opc-basic,
#   kind=ast,
#   comment=The oc.sh boom entry point (auto-dispatched by filename, zero oc.sh edits): migrate runs the crash-safe single-transaction cutover or a strictly read-only --dry-run plan over Store.reader(), and reclaim runs Boom.reclaim_step off the keeper; exit 0, 1 on error, and 75 when reclaim finds Boom unmigrated, each failure a JSON envelope under --json.,
# ]
def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "migrate":
        return _migrate(args)
    return _reclaim(args)


if __name__ == "__main__":
    sys.exit(main())
