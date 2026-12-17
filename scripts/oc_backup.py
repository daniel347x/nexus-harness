#!/usr/bin/env python3
"""Thin CLI shim for `oc.sh backup` delegating 100% of logic to `scripts/backup/*` (MasterSpec [ap:K22O85] §5.1)."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from backup import catalog, decisions, engine, health, vault
from backup.catalog import Catalog, DEFAULT_CONFIG_PATH as CONFIG_PATH, load_catalog
from backup.decisions import DecisionRequest, GuardError, cancel_decision, create_decision
from backup.engine import _run_capture, discover_units
from backup.vault import (
    EXIT_FAILED, TIERS, NoRoomError, SnapshotError, SyncBackWindowError,
    list_snapshots, local_now as _local_now, refuse_in_syncback_window, utc_now,
)

UNIT_DIR = Path("/etc/systemd/system")


def __getattr__(name: str) -> Any:
    if name in ("UNITS", "TIMERS"):
        return discover_units()[0 if name == "UNITS" else 1]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _to_catalog(cfg: Catalog | dict[str, Any]) -> Catalog:
    return cfg if isinstance(cfg, Catalog) else load_catalog(cfg["_path"])


def _ports_at(now: datetime | None) -> engine.BackupPorts:
    base = engine.default_ports()
    if now is None:
        return base

    class _FixedClock:
        def utc_now(self) -> datetime: return now
        def local_now(self) -> datetime: return _local_now()

    return engine.BackupPorts(base.systemd, base.library_settings, base.sudo_read, _FixedClock())


def load_config(path: Path | str | None = None) -> dict[str, Any]:
    cat = load_catalog(path)
    return dict(cat.raw, _path=str(cat.config_path))


def init(cfg: Catalog | dict[str, Any]) -> int:
    info = vault.init_vaults(_to_catalog(cfg))
    print(f"ready: {info['local_root']}, {info['stage_dir']}")
    return 0


def run_snapshot(cfg: Catalog | dict[str, Any], tier: str, now: datetime | None = None, library: str | None = None) -> tuple[int, dict[str, Any]]:
    return engine.run_tier(_to_catalog(cfg), tier, _ports_at(now), library=library)


def verify_backup(cfg: Catalog | dict[str, Any], snapshot: str | None = None, now: datetime | None = None) -> tuple[int, dict[str, Any]]:
    return engine.run_verify(_to_catalog(cfg), _ports_at(now), snapshot=snapshot)


def _read_reason(args: argparse.Namespace) -> str:
    if args.reason_file is not None:
        return sys.stdin.read().strip() if args.reason_file == "-" else Path(args.reason_file).read_text(encoding="utf-8").strip()
    return (args.reason or "").strip()


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="oc.sh backup: explicit WSL backup & decision engine")
    p.add_argument("--config", type=Path, help="default config/backup.json")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="prepare marked backup roots and staging folders (idempotent)")
    c = sub.add_parser("run", help="run one backup tier, then unconditional per-domain thinning")
    c.add_argument("--tier", choices=TIERS, required=True)
    g = c.add_mutually_exclusive_group()
    g.add_argument("--library", action="store_true")
    g.add_argument("--library-catch-up", action="store_true")
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("library", help="build daily/weekly credential-scrubbed Library sets")
    c.add_argument("--dry-run", action="store_true")
    wg = c.add_mutually_exclusive_group()
    wg.add_argument("--weekly", action="store_true")
    wg.add_argument("--no-weekly", action="store_true")
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("status", help="read-only 3-state health report (never writes health.json)")
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("due", help="issue initial N-10 backup-due deadline rings (role:primary only)")
    c.add_argument("--first", action="store_true", required=True)
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("verify", help="verify checksums, tar/SQLite/Git integrity, and delete receipts")
    c.add_argument("snapshot", nargs="?")
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("prune", help="plan or apply unconditional per-domain retention")
    pm = c.add_mutually_exclusive_group(required=True)
    pm.add_argument("--dry-run", action="store_true")
    pm.add_argument("--apply", action="store_true")
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("ack", help="acknowledge one domain alarm or all latched alarms")
    c.add_argument("domain", nargs="?")
    c.add_argument("--all", dest="all_domains", action="store_true")
    c = sub.add_parser("units", help="show or install dynamically discovered backup systemd units")
    c.add_argument("--install", action="store_true")
    c = sub.add_parser("list", help="list snapshots in the local backup vault")
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("restore", help="restore a group into a new side folder or a SQLite group in place")
    c.add_argument("group")
    c.add_argument("--from", dest="snapshot", required=True)
    c.add_argument("--repo")
    c.add_argument("--second-disk", action="store_true")
    rw = c.add_mutually_exclusive_group(required=True)
    rw.add_argument("--to")
    rw.add_argument("--in-place", action="store_true")
    c = sub.add_parser("unaccounted", help="list unrecognized watched-root entries and persistent degraded captures")
    c.add_argument("--json", action="store_true")
    c.add_argument("--all", dest="include_all", action="store_true")
    c = sub.add_parser("decide", help="record or cancel a delete, ignore, or allowlist decision")
    c.add_argument("--cancel", dest="cancel_id")
    c.add_argument("--action", choices=decisions.VALID_ACTIONS)
    c.add_argument("--by-role", choices=decisions.VALID_ROLES)
    c.add_argument("--by-ref")
    c.add_argument("--by-actor")
    rg = c.add_mutually_exclusive_group()
    rg.add_argument("--reason")
    rg.add_argument("--reason-file")
    c.add_argument("--group", choices=decisions.ALLOWLIST_GROUPS)
    c.add_argument("--apply", action="store_true")
    c.add_argument("--json", action="store_true")
    c.add_argument("paths", nargs="*")
    c = sub.add_parser("apply-decisions", help="execute pending approved delete decisions via backup.vault")
    c.add_argument("decision_id", nargs="?")
    c.add_argument("--takeover-shell", action="store_true")
    c.add_argument("--json", action="store_true")
    return p


# @beacon[
#   id=backup@main,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Thin <=250-line CLI dispatcher over scripts/backup covering init, run, library, status (read-only, Room-backed due rings, clock-free), due --first (primary-only N-10 initial rings), verify, prune, ack, units, list, restore, unaccounted, decide, and apply-decisions.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and dispatch directly to `scripts/backup/*`."""
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "units":
            return engine.install_or_show_units(load_config(args.config), args.install, unit_dir=UNIT_DIR, origin=__file__)
        cat = load_catalog(args.config)
        ports = engine.default_ports()
        if args.command == "init":
            info = vault.init_vaults(cat, ports.sudo_read)
            print(f"ready: {info['local_root']}, {info['stage_dir']}")
            return 0
        if args.command == "run":
            lib_mode = "always" if args.library else ("catch-up" if args.library_catch_up else None)
            code, entry = engine.run_tier(cat, args.tier, ports, library=lib_mode)
            if args.json: print(json.dumps(entry, indent=1, default=str))
            return code
        if args.command == "library":
            wk = True if args.weekly else (False if args.no_weekly else None)
            code, entry = engine.run_library(cat, ports, weekly=wk, dry_run=args.dry_run)
            if args.json: print(json.dumps(entry, indent=1, default=str))
            return code
        if args.command == "status":
            verdict = health.evaluate_status_with_due(cat, ports)
            print(json.dumps(verdict.to_dict(), indent=1) if args.json else health.render_text(verdict))
            return 0 if verdict.state in ("ok", "degraded") else EXIT_FAILED
        if args.command == "due":
            res = health.due_first(cat, store=ports.store, env=ports.env)
            print(json.dumps(res, indent=1) if args.json else f"issued {len(res['issued'])}, already present {len(res['already_present'])}")
            return 0
        if args.command == "verify":
            code, entry = engine.run_verify(cat, ports, snapshot=args.snapshot)
            if args.json: print(json.dumps(entry, indent=1, default=str))
            return code
        if args.command == "prune":
            code, res = engine.prune_now(cat, ports, apply=args.apply)
            if args.json:
                print(json.dumps(res, indent=1))
            elif args.apply:
                print(f"removed {len(res['removed'])}: {', '.join(res['removed']) or 'nothing'}")
            else:
                print(f"keep {len(res['keep'])} · remove {len(res['remove'])} · deferred {len(res['deferred'])}")
            return code
        if args.command == "ack":
            acked = health.ack_alarms(cat, cat.local_root, domain=args.domain, all_domains=args.all_domains, systemd_port=ports.systemd)
            print(f"acknowledged: {', '.join(acked)}" if acked else "no alarm is latched")
            return 0
        if args.command == "list":
            rows = engine.list_snapshots_summary(cat)
            if args.json:
                print(json.dumps(rows, indent=1))
            else:
                for r in rows:
                    print(f"{r['snapshot']}  tier={r['tier']}  groups={','.join(r['groups'])}  bytes={r['bytes']}")
            return 0
        if args.command == "restore":
            if args.in_place and (args.repo or args.second_disk):
                raise GuardError("--repo and --second-disk apply only to a Git side restore")
            done = (
                vault.restore_in_place(cat, args.group, args.snapshot, systemd_port=ports.systemd)
                if args.in_place
                else vault.restore_side(cat, args.group, args.snapshot, Path(args.to), repository=args.repo, second_disk=args.second_disk)
            )
            print(json.dumps(done, indent=1))
            return 0
        if args.command == "unaccounted":
            hp = cat.local_root / "receipts" / "health.json"
            ph = vault.read_json(hp) if hp.exists() else {}
            prev_notices = list(ph.get("notices") or []) if isinstance(ph, dict) else []
            entries = engine.scan_unaccounted(cat, cat.decisions_dir, prev_notices, include_ignored=args.include_all, persist_seen=False)
            print(json.dumps(entries, indent=1) if args.json else health.render_unaccounted(entries))
            return 0
        if args.command == "decide":
            if args.cancel_id:
                rec = cancel_decision(args.cancel_id, cat.decisions_dir)
                print(json.dumps(rec.to_dict(), indent=1) if args.json else f"cancelled {rec.decision_id}")
                return 0
            if not args.action or not args.by_role or not args.by_ref or not args.paths:
                raise GuardError("decide requires --action, --by-role, --by-ref, --reason/--reason-file, and PATH(s)")
            req = DecisionRequest(args.action, args.paths, args.by_role, args.by_ref, _read_reason(args), by_actor=args.by_actor, allowlist_group=args.group)
            rec = create_decision(req, cat, cat.decisions_dir)
            receipts = engine.apply_decisions(cat, decision_id=rec.decision_id, decisions_dir=cat.decisions_dir) if (args.apply and rec.action == "delete") else []
            payload = {"decision": rec.to_dict(), "receipts": [r.to_dict() for r in receipts]}
            print(json.dumps(payload, indent=1) if args.json else f"recorded {rec.decision_id} ({rec.action}; applied={len(receipts)})")
            return 0
        if args.command == "apply-decisions":
            receipts = engine.apply_decisions(cat, decision_id=args.decision_id, decisions_dir=cat.decisions_dir, takeover_shell=args.takeover_shell)
            print(json.dumps([r.to_dict() for r in receipts], indent=1) if args.json else f"applied {len(receipts)} decision(s)")
            return 0
    except (GuardError, SnapshotError, RuntimeError, OSError, ValueError) as error:
        print(f"oc.sh backup {args.command}: {error}", file=sys.stderr)
        return EXIT_FAILED
    except Exception as error:
        if type(error).__name__ in ("StateRefused", "StoreError"):
            print(f"oc.sh backup {args.command}: {error}", file=sys.stderr)
            return EXIT_FAILED
        raise
    return 2


if __name__ == "__main__":
    sys.exit(main())
