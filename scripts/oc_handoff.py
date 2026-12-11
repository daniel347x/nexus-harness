#!/usr/bin/env python3
"""Record a stop through the fenced bookkeeping owner and, for a context hand-over, seat its successor."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from conductor_bookkeeping import (
    BookkeepingError, BookkeepingRuntime, _journal_values, execute_handoff, parse_handoff_file, plan_handoff,
)
from engine.store import ProgNotMigrated


def parser():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("program", help="The existing program root")
    command.add_argument("--file", required=True, help="Absolute path to the small UTF-8 hand-over request, or - "
                                                       "for stdin")
    command.add_argument("--dry-run", action="store_true", help="Print a concise read-only plan summary (full JSON with --json); write and start nothing")
    command.add_argument("--json", action="store_true", help="Print the same plan or receipt as JSON")
    return command


async def run(args, *, runtime=None):
    """The executor checks the old caller's program hold before any stop, tidy or successor effect."""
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
        runtime = BookkeepingRuntime(wf)
        runtime.engine_authority = True
        return await carry(runtime)


def _fmt_sizes(sizes):
    state = (sizes or {}).get("state") or {}
    before, after = state.get("bytes_before_tidy"), state.get("bytes_after_tidy")
    basis = state.get("after_basis") or "projected"
    handle = state.get("handle") or "?"
    line = f"State: {handle} · {before} → {after} B ({basis})"
    prefixes = (sizes or {}).get("open_unit_prefixes") or []
    if prefixes:
        parts = [
            f"{p['unit']} ({p['prefix']} {p['bytes']} B)" if p.get("prefix") else f"{p['unit']} (no PREFIX)"
            for p in prefixes
        ]
        line += " · prefixes: " + ", ".join(parts)
    return line


def _render_dry_run(plan):
    from oc_binding import row_session_id
    session = _journal_values(plan.get("session") or {})
    num = session.get("number")
    num_s = f"-{int(num):03d}" if num is not None else "?"
    sid = row_session_id(session) or "?"
    st_state = session.get("state") or "?"
    occasion = (plan.get("input") or {}).get("occasion") or "?"
    profile = ((plan.get("context") or {}).get("policy") or {}).get("profile") or "?"
    lines = [
        "Dry run: no effects.",
        f"Program: {plan['program']} · state {plan['state']['handle']} · session {num_s} ({sid}, {st_state}) · {occasion} · profile {profile}",
    ]
    exp = plan.get("export") or {}
    st_before = (plan.get("state") or {}).get("value") or {}
    st_after = (plan.get("state_plan") or {}).get("after") or {}
    ver = (f" · v{st_before.get('version')} → v{st_after.get('version')}"
           if "version" in st_before or "version" in st_after else "")
    sha = f" · export {exp['sha256'][:12]}" if exp.get("sha256") else ""
    lines.append(_fmt_sizes(plan.get("sizes")) + ver + sha)

    inv_map = (plan.get("inventory") or {}).get("inventory") or {}
    sp = plan.get("state_plan") or {}
    unreviewed = list(sp.get("unreviewed_arrivals") or [])
    retired = [r for r in (sp.get("retired") or []) if r.get("class") != "record"]
    kept = max(0, len(inv_map) - len(retired) - len(unreviewed))
    tidy_detail = f"{kept} kept · {len(retired)} retired" + (f" · {len(unreviewed)} unreviewed" if unreviewed else "")
    lines.append(f"Tidy: {len(inv_map)} items ({tidy_detail})" if inv_map else "Tidy: 0 items")
    if unreviewed:
        missing = {key: inv_map[key] for key in unreviewed if key in inv_map}
        lines.append("Tidy unreviewed: " + json.dumps(missing, ensure_ascii=False))

    log_b = len((plan.get("log") or "").encode("utf-8"))
    rep_b = len((plan.get("report_note") or "").encode("utf-8"))
    hum_b = len((plan.get("human_note") or "").encode("utf-8"))
    rep_mode = f"continue {plan['existing_report']['handle']}" if plan.get("existing_report") else "new"
    lines.append(f"Pages: log {log_b} B · report ({rep_mode}) {rep_b} B · human {hum_b} B")

    parts = []
    reg = plan.get("registry_link") or {}
    if reg.get("number") is not None:
        parts.append(f"row -{int(reg['number']):03d} → report" + (" · close" if reg.get("close_after_link") else ""))
    card = plan.get("card") or {}
    card_s = ", ".join(f"{k} ({len(str(v).encode('utf-8'))} B)" for k, v in card.items()) if card else "none"
    parts.append(f"card: {card_s}")
    html = plan.get("html_link") or {}
    if isinstance(html.get("command"), list) and len(html["command"]) >= 3:
        parts.append(f"html: {html['command'][2]}")
    if plan.get("tethers"):
        parts.append(f"tethers: {len(plan['tethers'])}")
    if plan.get("development_artifacts"):
        parts.append(f"artifacts: {len(plan['development_artifacts'])}")
    if plan.get("halt_pins"):
        parts.append(f"halt pins: {len(plan['halt_pins'])}")
    lines.append("Links/card: " + " · ".join(parts))

    sr = plan.get("self_resume") or {}
    sf = plan.get("startup_facts") or {}
    if "noop" in sr:
        lines.append(f"Self-resume: none ({sr['noop']})")
    else:
        succ_num = sf.get("successor_number")
        succ_s = f"-{int(succ_num):03d}" if succ_num is not None else "?"
        seat = sr.get("successor") or {}
        seat_s = ""
        if seat:
            seat_s = f" · seat {seat.get('model') or 'inherit'}" + (f"#{seat['variant']}" if seat.get("variant") else "")
        unres = len(sf.get("unresolved") or [])
        carried = len(((sf.get("return_observations") or {}).get("carried_ids") or []))
        lines.append(f"Self-resume: exit {sr.get('raw_exit')} · successor {succ_s}{seat_s} · {unres} unresolved · {carried} carried returns")
        if sr.get("raw_exit") != 0 and sr.get("output"):
            lines.append(sr["output"])

    steps = plan.get("steps") or []
    lines.append(f"Effects ({len(steps)}): " + " → ".join(steps))
    return "\n".join(lines)


def render(receipt):
    if "outcome" not in receipt:
        return _render_dry_run(receipt)
    produce = receipt.get("produce") or {}
    handles = ["Receipt: " + (produce.get("receipt") or "Publication is pending.")]
    if produce.get("report"):
        handles.append("Report: " + produce["report"])
    if produce.get("human"):
        handles.append("Human: " + produce["human"])
    lines = [
        f"Conductor hand-over: {receipt['outcome']} · {receipt['operation']}",
        " · ".join(handles),
        "Journal: " + receipt["journal"],
    ]
    if receipt.get("sizes"):
        lines.append(_fmt_sizes(receipt["sizes"]))
    tidy_inv = (receipt.get("tidy_inventory") or {}).get("inventory") or {}
    if tidy_inv:
        lines.append(f"Tidy: {len(tidy_inv)} reviewed")
    observations = receipt.get("observations", {})
    lines.append("Return observations: " + observations.get("path", "The path is not yet available."))
    if observations.get("ids"):
        lines.append("Emitted or updated ids: " + ", ".join(observations["ids"]))
    lines += observations.get("limitations", [])
    successor = receipt.get("successor", {})
    bound = successor.get("status") == "bound"
    if bound:
        lines.append(f"Successor seated: -{successor['number']:03d} ({successor['target']}); ignition and binding established.")
    elif successor.get("target"):
        lines.append(f"Successor evidence: {successor['target']} · phase {successor.get('phase', 'unknown')}; reconcile this session.")
    if not bound:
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
#   comment=The public hand-over adapter delegates writes to execute_handoff; before cutover ProgNotMigrated prints bookkeeping_migration_pending and exits 75, and a retired-Conductor exit 5 propagates before stop or successor effects. Keep read-only dry-run plans, concise receipts, actual successor evidence and existing doubtful-launch recovery.,
# ]
def main(argv=None):
    """The shared engine owns the operation; this adapter reads, prints and maps exits."""
    args = parser().parse_args(argv)
    try:
        receipt = asyncio.run(run(args))
    except ProgNotMigrated as error:
        value = {"outcome": "failed", "step": "check", "code": "bookkeeping_migration_pending",
                 "message": str(error)}
        print(json.dumps(value, ensure_ascii=False) if args.json
              else f"handoff: bookkeeping_migration_pending: {error}", file=sys.stderr)
        return 75
    except BookkeepingError as error:
        value = {"outcome": error.outcome, "step": error.step, "code": error.code, "message": str(error)}
        print(json.dumps(value, ensure_ascii=False) if args.json else f"handoff: {error.step}: {error}", file=sys.stderr)
        return 2 if error.step == "check" else 3 if error.outcome == "unknown" else 4
    print(json.dumps(_journal_values(receipt), ensure_ascii=False, indent=2) if args.json else render(receipt))
    return 0 if "outcome" not in receipt or receipt["outcome"] == "completed" else 3 if receipt["outcome"] == "unknown" else 4


if __name__ == "__main__":
    raise SystemExit(main())
