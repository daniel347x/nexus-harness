#!/usr/bin/env python3
"""Carry an authored return through the fenced bookkeeping owner, then observe its explicitly named work."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from conductor_bookkeeping import BookkeepingError, BookkeepingRuntime, execute_step, pack_finished, plan_step
from engine.store import ProgNotMigrated


def parser():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("page", nargs="?", help="The one authored return page, by AP-ID or UUID")
    command.add_argument("--pack", action="store_true", help="Run the daily bookkeeping cut and Library pack without a return page")
    command.add_argument("--max", dest="max_s", type=int, help="Pass this many seconds unchanged to each existing wait owner")
    command.add_argument("--dry-run", action="store_true", help="Print the read-only plan; write and start nothing")
    command.add_argument("--json", action="store_true", help="Print the same plan or receipt as JSON")
    return command


def exit_code(receipt):
    if receipt.get("kind") == "pack":
        return 0 if receipt["ok"] else 4
    if receipt.get("kind") == "step" and "outcome" not in receipt:
        return 0
    return {"completed": 0, "still running": 3, "unknown": 3, "failed": 4,
            "observation unknown": 5, "in progress": 3}.get(receipt.get("outcome"), 3)


async def run(args, *, runtime=None):
    """Delegate mutations to execute_step, whose program hold fence runs before its journal or effects."""
    if args.pack:
        return await asyncio.to_thread(pack_finished, dry_run=args.dry_run,
                                       directory=getattr(runtime, "journal_directory", None))
    async def carry(owner):
        operation = plan_step if args.dry_run else execute_step
        return await operation(args.page, runtime=owner, max_s=args.max_s)
    if runtime is not None:
        return await carry(runtime)
    # SealClient is the existing oc_common.WorkflowyHTTP client: fresh connection per request
    # and no SDK SSE cap, so the complete archive-inclusive inventory reads above the 16 MiB
    # reply limit and the client survives idle gaps across the wait
    # (the oc_archive_daily.daily and oc_view_run.owner precedents).
    from oc_seal import SealClient as Workflowy
    async with Workflowy() as wf:
        runtime = BookkeepingRuntime(wf)
        runtime.engine_authority = True
        return await carry(runtime)


def render(receipt):
    if receipt.get("kind") == "pack":
        state = "dry run" if receipt["dry_run"] else "completed" if receipt["ok"] else "failed"
        lines = [f"Conductor bookkeeping pack: {state}",
                 f"Inputs cut: {receipt['cut']} · folders packed: {receipt['packed']} · abandoned: {receipt['abandoned']}",
                 f"Skipped locked operations: {receipt['skipped_locked']}",
                 f"Unreadable seal holds: {receipt['held_unreadable_seal']}"]
        lines += [f"Library pack: {item['path']}" for item in receipt["archives"]]
        if receipt["error"]:
            lines.append(receipt["error"])
        return "\n".join(lines)
    if "outcome" not in receipt:
        return "Dry run: no effects.\n" + json.dumps(receipt, ensure_ascii=False, indent=2)
    lines = [f"Conductor step: {receipt['outcome']} · {receipt['operation']}",
             f"Receipt: {receipt['produce'].get('receipt') or 'Publication is pending.'}",
             f"Journal: {receipt['journal']}"]
    for key, value in receipt.get("starts", {}).items():
        lines.append(f"Job {key}: {value['status']} · {value.get('target') or 'Native identity is not established.'}")
    for value in receipt.get("waits", {}).get("observed", []):
        lines += [f"Wait {value['target']}: raw exit {value['raw_exit']} · bound {value['max_s']} seconds",
                  value.get("output", "")]
        if value["raw_exit"] != 0:
            lines.append("Re-arm: " + value["rearm"])
    for value in receipt.get("waits", {}).get("remaining", []):
        lines.append("Remaining wait: " + value["rearm"])
    owner = receipt.get("wait_owner") or receipt.get("waits", {}).get("owner")
    if owner:
        lines.append(f"Wait owner: {owner}")
    if receipt.get("state_bytes_after") is not None:
        lines.append(f"State bytes after: {receipt['state_bytes_after']} · {receipt['state_bytes_basis']} · {receipt['state_handle']}")
    inventory = receipt.get("tidy_inventory")
    if inventory:
        lines += ["Tidy inventory:", *inventory["lines"], json.dumps({"inventory": inventory["inventory"]}, ensure_ascii=False)]
    observations = receipt.get("observations", {})
    lines += [f"Return observations: {observations.get('path', 'The path is not yet available.')}",
              "Emitted or updated ids: " + (", ".join(observations.get("ids", [])) or "None established.")]
    lines += observations.get("limitations", [])
    for key, value in receipt.get("pending", {}).items():
        lines.append(f"Unfinished effect {key}: {value['message']}")
    lines.append(receipt["next"])
    return "\n".join(lines)


# @beacon[
#   id=oc-step@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Execute through the bookkeeping owner's Conductor hold fence, or replay its stored final receipt; before cutover ProgNotMigrated prints bookkeeping_migration_pending and exits 75, and a retired writer's exit 5 propagates unchanged. Dry runs remain read-only and --pack remains the existing programless daily cut. Preserve native wait outcomes and exact re-arms without deciding the next job.,
# ]
def main(argv=None):
    """Adapt authored steps and the daily store pass to the shared engine."""
    command = parser()
    args = command.parse_args(argv)
    if not args.pack and not args.page:
        command.error("the following arguments are required: page (unless --pack is given)")
    try:
        receipt = asyncio.run(run(args))
    except ProgNotMigrated as error:
        value = {"outcome": "failed", "step": "check", "code": "bookkeeping_migration_pending",
                 "message": str(error)}
        print(json.dumps(value, ensure_ascii=False) if args.json
              else f"step: bookkeeping_migration_pending: {error}", file=sys.stderr)
        return 75
    except BookkeepingError as error:
        value = {"outcome": error.outcome, "step": error.step, "code": error.code, "message": str(error)}
        print(json.dumps(value, ensure_ascii=False) if args.json else f"step: {error.step}: {error}", file=sys.stderr)
        return 2 if error.step == "check" else 3 if error.outcome == "unknown" else 4
    print(json.dumps(receipt, ensure_ascii=False, indent=2) if args.json else render(receipt))
    return exit_code(receipt)


if __name__ == "__main__":
    raise SystemExit(main())
