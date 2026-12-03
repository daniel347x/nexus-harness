#!/usr/bin/env python3
"""Record a Conductor-authored stop and, for a context hand-over, seat its successor."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from conductor_bookkeeping import (
    BookkeepingError, BookkeepingRuntime, _journal_values, execute_handoff, parse_handoff_file, plan_handoff,
)


def parser():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("program", help="The existing program root")
    command.add_argument("--file", required=True, help="Absolute path to the small UTF-8 hand-over request, or - "
                                                       "for stdin")
    command.add_argument("--dry-run", action="store_true", help="Print the complete read-only plan; write and start nothing")
    command.add_argument("--json", action="store_true", help="Print the same plan or receipt as JSON")
    return command


async def run(args, *, runtime=None):
    if args.file != "-":
        path = Path(args.file)
        if not path.is_absolute():
            raise BookkeepingError("--file must be an absolute path to the UTF-8 hand-over request, or - for stdin.")
    try:
        from oc_common import read_text_source
        request = parse_handoff_file(read_text_source(args.file, strip=False), args.program)
    except (OSError, UnicodeError, SystemExit) as error:
        raise BookkeepingError(f"The hand-over request could not be read: {error}") from error
    async def carry(owner):
        operation = plan_handoff if args.dry_run else execute_handoff
        return await operation(args.program, request, runtime=owner)
    if runtime is not None:
        return await carry(runtime)
    # SealClient is the existing oc_common.WorkflowyHTTP client: fresh connection per request
    # and no SDK SSE cap, so the complete archive-inclusive inventory reads above the 16 MiB
    # reply limit and the client survives idle gaps across the self-resume subprocess
    # (the oc_archive_daily.daily and oc_view_run.owner precedents).
    from oc_seal import SealClient as Workflowy
    async with Workflowy() as wf:
        return await carry(BookkeepingRuntime(wf))


def render(receipt):
    if "outcome" not in receipt:
        # Insertion order is the dry-run contract, not an alphabetic JSON key order.
        fields = (
            ("Resolved identities", {"program": receipt["program"], "state": receipt["state"]["handle"],
                                     "session": receipt["session"], "policy": receipt["context"]["policy"]}),
            ("export", receipt["export"]), ("inventory", receipt["inventory"]),
            ("candidate", receipt["candidate"]), ("sizes", receipt["sizes"]), ("log", receipt["log"]),
            ("report", receipt["report_note"]), ("human", receipt["human_note"]),
            ("tethers", receipt["tethers"]), ("development_artifacts", receipt["development_artifacts"]),
            ("registry_link", receipt["registry_link"]), ("html_link", receipt["html_link"]),
            ("self_resume", receipt["self_resume"]), ("startup_facts", receipt["startup_facts"]),
            ("card", receipt["card"]), ("Ordered effects", receipt["steps"]),
        )
        return "Dry run: no effects.\n\n" + "\n\n".join(
            heading + "\n" + (value if isinstance(value, str) else json.dumps(_journal_values(value), ensure_ascii=False, indent=2))
            for heading, value in fields)
    lines = [f"Conductor hand-over: {receipt['outcome']} · {receipt['operation']}",
             "Receipt: " + (receipt["produce"].get("receipt") or "Publication is pending."),
             "Journal: " + receipt["journal"]]
    if receipt.get("sizes"):
        lines += ["Size observations:", json.dumps(receipt["sizes"], ensure_ascii=False, indent=2)]
    if receipt.get("tidy_inventory"):
        lines += ["Tidy inventory:", *receipt["tidy_inventory"]["lines"],
                  json.dumps({"inventory": receipt["tidy_inventory"]["inventory"]}, ensure_ascii=False)]
    observations = receipt.get("observations", {})
    lines += ["Return observations: " + observations.get("path", "The path is not yet available."),
              "Emitted or updated ids: " + (", ".join(observations.get("ids", [])) or "None established.")]
    lines += observations.get("limitations", [])
    successor = receipt.get("successor", {})
    if successor.get("status") == "bound":
        lines.append(f"Successor seated: -{successor['number']:03d} ({successor['target']}); ignition and binding established.")
    elif successor.get("target"):
        lines.append(f"Successor evidence: {successor['target']} · phase {successor.get('phase', 'unknown')}; reconcile this session.")
    if "raw_exit" in successor:
        lines.append(f"Self-resume raw exit: {successor['raw_exit']}")
    if successor.get("output"):
        lines += ["Self-resume owner output:", successor["output"]]
    if successor.get("error"):
        lines.append("Self-resume reconciliation: " + successor["error"])
    for name, value in receipt.get("pending", {}).items():
        lines.append(f"Unfinished effect {name}: {value['message']}")
    if receipt.get("manual_resume"):
        lines += ["No successor session was created, as established by the launch evidence. Open a fresh session and paste:",
                  receipt["manual_resume"]]
    lines.append(receipt["next"])
    return "\n".join(lines)


# @beacon[
#   id=oc-handoff@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The public hand-over command executes the authored facts file (or stdin) by default or prints the complete read-only plan; expose receipts actual successor evidence kept inventory HTML and measuring-only sizes without deciding what to keep or weakening doubtful-launch recovery.,
# ]
def main(argv=None):
    """The shared engine owns the operation; this adapter reads, prints and maps exits."""
    args = parser().parse_args(argv)
    try:
        receipt = asyncio.run(run(args))
    except BookkeepingError as error:
        value = {"outcome": error.outcome, "step": error.step, "code": error.code, "message": str(error)}
        print(json.dumps(value, ensure_ascii=False) if args.json else f"handoff: {error.step}: {error}", file=sys.stderr)
        return 2 if error.step == "check" else 3 if error.outcome == "unknown" else 4
    print(json.dumps(_journal_values(receipt), ensure_ascii=False, indent=2) if args.json else render(receipt))
    return 0 if "outcome" not in receipt or receipt["outcome"] == "completed" else 3 if receipt["outcome"] == "unknown" else 4


if __name__ == "__main__":
    raise SystemExit(main())
