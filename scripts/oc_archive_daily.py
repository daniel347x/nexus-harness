#!/usr/bin/env python3
"""The daily archive run: cut clean full programs, seal quiet done quick programs, archive sealed heads and pending cuts.

    oc.sh archive_daily                         dry run: show cuts, quick seals and sealed archives
    oc.sh archive_daily --apply                 apply those plans in one archive batch
    oc.sh archive_daily --program "[ap:X]" …    only these programs (repeatable)
    oc.sh archive_daily --sealed-only           skip cuts and pending pieces; use --limit N for a smaller batch
    oc.sh archive_daily --export-only [--apply] only the archive step, e.g. after attended
                                                `oc.sh archive_cut --apply` runs with keep overrides

The archive step is the documented hand procedure, once per run for the whole batch: one
`system.cache.refresh` (only when something is pending; a failed refresh stops the step), then for
each pending earlier-record Dock `node.export` with `output_file` into the Manager Library's
workflowy/ folder, `node.delete` only on `verified: true` with the node count the cut ledger expects,
then one `system.archives.list` naming each file's state (dormant until the daemon's next cache
refresh has seen the Dock gone, then active). It never overrides a keep list: `oc.sh archive_cut
--narrow-keep/--empty-keep` are for an attended run. A plan is clean when ConductorState reads, its
own live keep list is used and every keep handle resolves, and at least --min-mib would move. A keep
handle naming a live node outside the program root (an external write target) is a printed warning,
not a hold: it can never be in the cut.

Receipts: the cut ledger (`~/.local/state/opencode-companion/archive/cuts.jsonl`, OC_ARCHIVE_LEDGER)
and one report per run (`…/archive/daily/daily-‹UTC›.json`, with every program's captured output).
Exit 0 ran (holds are not errors) · 1 error · 2 another archive run holds the lock.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import html

import oc_archive_alerts as alerts
import oc_archive_cut as cut
from oc_archive_inventory import InventoryIncomplete
from oc_common import quick_policy
from oc_archive_sealed import archive_batch
from oc_view import Workflowy

MIB = 1024 * 1024


def report_dir():
    return cut.ledger_path().parent / "daily"


UNFOUND_KEEP = re.compile(r"keep_writable: (\S+) not found \(outside the inventory or a typo\)$")
PLACED_TEXT = {"inside": "{} is under the program root but missing from the inventory",
               "archived": "{} is only in an export archive, not live"}


def daemon_handle(token):
    """The daemon's spelling of an inventory keep token: UUID-shaped stays, anything else is an AP core."""
    value = token.strip()
    if re.fullmatch(r"[a-f0-9]{8,}(?:-[a-f0-9]+)*", value, re.I):
        return value
    return "[ap:" + re.sub(r"^(?:\[ap:|ap:|\[)|\]$", "", value, flags=re.I).upper() + "]"


async def place_unfound_keeps(wf, root, warnings):
    """Where each keep handle the inventory could not find sits, by handle: one node.ancestors call each.

    outside: a live node beyond the program root, which can never be in the cut · inside: under the
    root yet missing from the inventory · archived: only in an export archive · nowhere: no node
    carries it · unknown: the call failed otherwise (an ambiguous handle, a daemon error).
    """
    root_id, placed = root.get("id") or root["uuid"], {}
    for warning in warnings:
        match = UNFOUND_KEEP.match(warning)
        if not match or match[1] in placed:
            continue
        try:
            reply = await cut.jcall(wf, "node", "ancestors", {"node_handle": daemon_handle(match[1]), "detail": "full",
                                                             "metrics": False, "markers": False})
        except (RuntimeError, ValueError) as error:
            placed[match[1]] = {"where": "nowhere" if "did not resolve" in str(error) else "unknown",
                                "error": str(error)[:200]}
            continue
        chain = reply.get("rows") or []
        where = ("archived" if reply.get("archived") or reply.get("archive_warning") else "unknown" if not chain
                 else "inside" if root_id in [r.get("id") for r in chain] else "outside")
        placed[match[1]] = {"where": where, "title": cut.title(chain[-1]) if chain else ""}
    return placed


# @beacon[
#   id=oc-archive-daily@plan_holds,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Why an unattended run must not apply a plan: unreadable ConductorState (named with its YAML error when the caller found it), no live keep list (absent, null or read from history), an ambiguous keep handle or one the inventory cannot find that is not a live node outside the program root (such a node is only a warning: it can never be in the cut) and is not a description word (oc_archive_alerts.prose_keep_tokens), a parent cycle, or any keep override.,
# ]
def plan_holds(plan, placed=None, *, prose=(), state_reason=None):
    """Reasons an unattended run leaves this plan for a person; empty means clean.

    placed (place_unfound_keeps) settles keep handles the inventory could not find: a live node
    outside the program root never holds; one under the root, only archived, or nowhere still does,
    unless `prose` names it a description word ('RESULT' after a handle, a git hash). state_reason
    replaces the bare 'ConductorState does not parse' with where and why.
    """
    warnings, holds, placed = plan.get("warnings") or [], [], placed or {}
    if any(w.startswith("conductor_state_missing_or_malformed") for w in warnings):
        holds.append(state_reason or "ConductorState does not parse")
    if plan.get("keep_source") is None:
        holds.append("no keep list recorded (keep_writable absent or null)")
    elif plan.get("keep_source") != "live":
        holds.append(f"keep list read from history ({plan['keep_source'].split(':')[-1]}), not the live ConductorState")
    unresolved = []
    for w in warnings:
        if w.startswith("keep_writable: "):
            text = w.split(": ", 1)[1]
            handle = text.split(" ", 1)[0]
            where = (placed.get(handle) or {}).get("where")
            if where != "outside" and handle not in prose:
                unresolved.append(PLACED_TEXT[where].format(handle) if where in PLACED_TEXT else text)
    if unresolved:
        holds.append("keep handles that do not resolve: " + "; ".join(unresolved))
    if any(w.startswith("parent_pointer_cycle") for w in warnings):
        holds.append("parent-pointer cycle")
    if plan.get("keep_overrides"):
        holds.append("keep override in the plan")
    return holds


def short(text, n=60):
    text = text.split(" — ", 1)[0]
    return text if len(text) <= n else text[:n - 1] + "…"


def folder_notes(plan):
    notes = []
    for w in plan.get("warnings") or []:
        match = re.match(r"keep_writable_names_folder: (\S+) (.*) \(([^()]*)\) keeps (.*?) beneath it", w)
        if match:
            notes.append(f"{match[1]} {short(match[2], 40)} ({match[3]}) keeps {match[4]}")
    return notes


def outside_notes(placed):
    return [f"{handle} {short(p['title'], 40)}".strip() for handle, p in placed.items() if p["where"] == "outside"]


async def discover(wf, failures):
    """Find live unsealed full programs and retain transient read failures in the daily receipt."""
    import oc_seal_status
    listing = await oc_seal_status.unsealed(wf)
    failures.extend({"program": row["root"], "title": row.get("title"), "outcome": "error",
                     "error": f"root read failed: {row['detail']}"}
                    for row in listing["programs"] if row.get("error") == "transient")
    return [row["root"] for row in listing["programs"]
            if row.get("kind") == "full" and not row.get("archived") and not row.get("error")]


# @beacon[
#   id=oc-archive-daily@one_program,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One unsealed full program: plan and cut it when clean; a quick program whose root records do not parse is held as such (never planned as a full program); a held or failed program carries its Workflowy size (tree_bytes) and the exact reason (the ConductorState YAML error and line, keep-list words read as prose).,
# ]
async def one_program(wf, program, args):
    """Plan and cut a clean program; report an all-kept recheck as held, not a cut."""
    log, row = io.StringIO(), {"program": program}
    try:
        with redirect_stdout(log):
            root, parent, rows, interface, state = await cut.read_program(wf, program)
        row["title"] = cut.title(root)
        misread = alerts.quick_records_error(interface, root.get("note"))
        if misread:
            row.update(outcome="held", eligible=0, kept=0, holds=[misread], folders=[], outside=[], keep_placed={},
                       moves=0, owner=alerts.owner_probe(interface))
            raise _Held
        if quick_policy(html.unescape(root.get("note") or "")):
            row.update(outcome="quick", eligible=0, kept=0, holds=[], moves=0)  # sealed and archived whole, never cut
            raise _Held
        with redirect_stdout(log):
            plan = cut.plan_cut(root, rows, interface, state)
            plan["warnings"] = root.get("_read_warnings", []) + plan["warnings"]
            cut.print_plan(plan)
        placed = await place_unfound_keeps(wf, root, plan["warnings"])
        prose = alerts.prose_keep_tokens(plan.get("keep_nodes"), placed)
        unread = any(w.startswith("conductor_state_missing_or_malformed") for w in plan["warnings"])
        row.update(eligible=plan["summary"]["eligible"]["bytes"], kept=plan["summary"]["kept"]["bytes"],
                   holds=plan_holds(plan, placed, prose=prose,
                                    state_reason=alerts.state_parse_reason(rows, root["id"]) if unread else None),
                   folders=folder_notes(plan), outside=outside_notes(placed), keep_placed=placed,
                   keep_prose=sorted(prose), moves=len(plan["program"]) + len(plan["working"]))
        if row["holds"]:
            row["outcome"] = "held"
        elif not row["moves"] or row["eligible"] < args.min_mib * MIB:
            row["outcome"] = "nothing_to_cut"
        elif not args.apply:
            row["outcome"] = "would_cut"
        else:
            with redirect_stdout(log):
                receipt = await cut.apply_cut(wf, root, parent, plan, print_next=False)
            row.update(moved=receipt["moved"] if receipt else 0,
                       moved_bytes=receipt["bytes"] if receipt else 0, planned=row["moves"])
            if receipt:
                row.update(outcome="cut", dock=receipt["dock_ap"] or receipt["dock"])
            else:
                row.update(outcome="held", holds=["all planned subtrees were kept by current evidence"])
        if row["outcome"] == "held":
            row["owner"] = alerts.owner_probe(interface)
    except _Held:
        pass
    except (InventoryIncomplete, ValueError, RuntimeError, KeyError, OSError) as error:
        row.update(outcome="error", error=f"{type(error).__name__}: {str(error)[:300]}")
    row["tree_bytes"] = await alerts.tree_bytes(wf, program)
    row["log"] = log.getvalue()
    return row


class _Held(Exception):
    """one_program's early exit once the row already says why the program is held."""


def pending_cuts(events):
    """Cuts whose Dock has not been deleted (or found empty), merged per Dock in ledger order."""
    done = {e["dock"] for e in events if e.get("event") in ("deleted", "empty_removed", "gone")}
    pending = {}
    for e in events:
        if e.get("event") != "cut" or e["dock"] in done:
            continue
        p = pending.setdefault(e["dock"], {**e, "nodes": 0, "moved": 0, "bytes": 0, "working_lane": 0})
        for key in ("nodes", "moved", "bytes", "working_lane"):
            p[key] += e.get(key, 0)
        if e.get("dock_nodes"):
            p["dock_nodes"] = e["dock_nodes"]  # the newest whole-Dock count wins
    return list(pending.values())


def expected_nodes(p):
    """What the Dock's export must hold: its last live count, else the Dock plus every recorded move."""
    return p.get("dock_nodes") or 1 + p["nodes"] + (1 if p["working_lane"] else 0)


# @beacon[
#   id=oc-archive-daily@export_pending,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The shared archive batch refreshes once for staged heads or pending cuts, runs verified earlier-record exports and the sealed heads' post-refresh check, then lists archive states once. With no heads the cut export behavior is unchanged.,
# ]
async def export_pending(wf, apply, *, include_cuts=True, after_refresh=None):
    """Archive pending cuts and run an optional staged-head pass before the single archive listing."""
    pending = pending_cuts(cut.ledger_read()) if include_cuts else []
    rows = []
    if not pending and after_refresh is None:
        return rows, {}
    if not apply:
        return [{"dock": p.get("dock_ap") or p["dock"], "program": p["program"], "file": p["file"],
                 "outcome": "pending", "bytes": p["bytes"]} for p in pending], {}
    try:
        refresh = await cut.jcall(wf, "system", "cache.refresh", {})
    except (RuntimeError, ValueError) as error:
        return [{"outcome": "refresh_failed", "error": str(error)[:300], "pending": len(pending)}], {}
    for p in pending:
        dock, row = p["dock"], {"dock": p.get("dock_ap") or p["dock"], "program": p["program"], "file": p["file"],
                                "bytes": p["bytes"]}
        rows.append(row)
        expected = expected_nodes(p)
        local = Path(cut.oc_history_settings.load().library_dir) / "workflowy" / Path(p["file"].replace("\\", "/")).name
        if local.exists():
            row.update(outcome="held", why=f"{local.name} already exists; never overwritten")
            continue
        try:
            ack = await cut.jcall(wf, "node", "export", {"node_handle": dock, "output_file": p["file"],
                                                          "archive_name": p["name"]})
        except RuntimeError as error:
            if "not found" in str(error).lower() or "NodeNotFound" in str(error):
                cut.ledger_append({"event": "gone", "dock": dock, "why": str(error)[:200]})
                row.update(outcome="gone", why="the Dock no longer exists; nothing to archive")
            else:
                row.update(outcome="export_failed", why=str(error)[:300])
            continue
        count = ack.get("node_count")
        if count == 1 and expected > 1:
            row.update(outcome="held", why="the export holds only the Dock: the cache has not caught up; retried next run")
            local.unlink(missing_ok=True)
            continue
        if ack.get("verified") is not True or count != expected:
            if isinstance(count, int) and count < expected:
                local.unlink(missing_ok=True)  # our own short file from a stale cache; the next run retries
                why = f"exported {count} of {expected} nodes (stale cache); file removed, retried next run"
            else:
                why = f"verified={ack.get('verified')}, {count} nodes where the ledger expects {expected}; kept, not deleted"
            cut.ledger_append({"event": "export_held", "dock": dock, "file": p["file"], "why": why})
            row.update(outcome="held", why=why)
            continue
        cut.ledger_append({"event": "exported", "dock": dock, "file": p["file"], "nodes": count,
                           "bytes_written": ack.get("bytes_written"), "nodes_sha256": ack.get("nodes_sha256")})
        try:
            await cut.jcall(wf, "node", "delete", {"node_handle": dock})
        except RuntimeError as error:
            row.update(outcome="exported_not_deleted", why=str(error)[:300], nodes=count)
            continue
        cut.ledger_append({"event": "deleted", "dock": dock, "file": p["file"]})
        row.update(outcome="archived", nodes=count, bytes_written=ack.get("bytes_written"))
    if after_refresh is not None:
        await after_refresh(refresh)
    states = {}
    try:
        listing = await wf.call("system", "archives.list", {})
        for line in listing.splitlines():
            match = re.match(r"^(\S+\.json) · (\w+)", line)
            if match:
                states[match[1]] = match[2]
    except Exception as error:  # noqa: BLE001 — the listing is a report, never a reason to fail the run
        states["_error"] = str(error)[:200]
    for row in rows:
        if row.get("file"):
            row["state"] = states.get(Path(row["file"].replace("\\", "/")).name)
    return rows, states


def mib(n):
    return f"{(n or 0) / MIB:.1f} MiB"


def line_for(row):
    name = f"{short(row.get('title') or '')} {row['program']}".strip()
    out = row["outcome"]
    if out == "cut":
        text = f"cut {row['moved']} of {row['planned']} subtrees, {mib(row['moved_bytes'])} → {row['dock']}"
    elif out == "would_cut":
        text = f"would cut {row['moves']} subtrees, {mib(row['eligible'])}"
    elif out == "nothing_to_cut":
        text = f"nothing to cut ({mib(row['eligible'])} eligible)"
    elif out == "quick":
        text = "a quick program whose records parse: sealed and archived whole when done, never cut"
    elif out == "held":
        size = f"{mib(row['tree_bytes'])} in Workflowy, " if row.get("tree_bytes") is not None else ""
        text = f"held ({size}{mib(row['eligible'])} eligible): " + "; ".join(row["holds"])
    else:
        size = f" ({mib(row['tree_bytes'])} in Workflowy)" if row.get("tree_bytes") is not None else ""
        text = f"error{size}: " + row.get("error", "")
    if row.get("keep_prose"):
        text += " · keep-list words read as prose, not handles: " + ", ".join(row["keep_prose"])
    if row.get("owner"):
        text += f" · {alerts.owner_short(row['owner'])}"
    if row.get("outside"):
        text += " · ⚠️ keep list names a node outside the program (never in the cut): " + "; ".join(row["outside"])
    if row.get("folders"):
        text += " · ⚠️ keep list names a whole folder: " + "; ".join(row["folders"])
    return f"📦 {name} · {text}"


def export_line(row):
    if row["outcome"] == "refresh_failed":
        return f"🗄️ archive step stopped: cache.refresh failed ({row['error']}); {row['pending']} cuts stay pending"
    text = {"archived": f"archived {row.get('nodes')} nodes → {Path(row['file'].replace(chr(92), '/')).name} "
                        f"({row.get('state') or 'state unknown'})",
            "pending": f"pending export, {mib(row.get('bytes'))} → {Path(row['file'].replace(chr(92), '/')).name}"
            }.get(row["outcome"], f"{row['outcome']}: {row.get('why', '')}")
    return f"🗄️ {row['dock']} ({row['program']}) · {text}"


async def daily(args):
    started = datetime.now(timezone.utc)
    report = {"started": started.isoformat(), "apply": args.apply, "min_mib": args.min_mib, "programs": [], "archives": [],
              "selected": bool(args.program or args.export_only or args.sealed_only)}  # not a whole run
    async with Workflowy() as wf:
        if not (args.export_only or args.sealed_only):
            programs = args.program or await discover(wf, report["programs"])
            for row in report["programs"]:
                print(line_for(row), flush=True)
            for program in programs:
                row = await one_program(wf, program, args)
                report["programs"].append(row)
                print(line_for(row), flush=True)
        report.update(await archive_batch(wf, args, export_pending))
        for row in report["archives"]:
            print(export_line(row), flush=True)
    cut_bytes = sum(r.get("moved_bytes") or 0 for r in report["programs"])
    archived = sum(1 for r in report["archives"] if r["outcome"] == "archived")
    report["finished"] = datetime.now(timezone.utc).isoformat()
    path = report_dir() / f"daily-{started:%Y%m%dT%H%M%SZ}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    mode = "" if args.apply else "DRY RUN · "
    held = alerts.held_summary(report)
    print(f"📦 {mode}{len(report['programs'])} programs planned · {mib(cut_bytes)} cut · {archived} pieces archived · "
          f"{report['sealed_summary']}{held + ' · ' if held else ''}report {path}", flush=True)
    return 0


# @beacon[
#   id=oc-archive-daily@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The daily archive command is dry run by default. Apply shares the cut lock and one refresh across pending pieces and staged sealed heads. The sealed-only and limit flags also allow a focused run.,
# ]
def main(argv=None):
    """Run the archive preview or apply it under the existing cut lock."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="apply cuts, quick seals and archives (default: dry run)")
    parser.add_argument("--program", action="append", metavar="HANDLE", help="only this program (repeatable)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export-only", action="store_true", help="only the archive step for pending cuts")
    mode.add_argument("--sealed-only", action="store_true", help="only quick seals and sealed program archives")
    parser.add_argument("--limit", type=int, metavar="N", help="at most N quick seals and N sealed head exports")
    parser.add_argument("--min-mib", type=float, default=1.0, help="smallest cut worth a piece, in MiB (default 1)")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    try:
        if not args.apply:
            return asyncio.run(daily(args))
        import fcntl
        with open(f"{tempfile.gettempdir()}/oc_archive_cut.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("archive_daily: another archive run holds the lock; nothing done", file=sys.stderr)
                return 2
            return asyncio.run(daily(args))
    except (ValueError, RuntimeError, KeyError, OSError) as error:
        print(f"archive_daily: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
