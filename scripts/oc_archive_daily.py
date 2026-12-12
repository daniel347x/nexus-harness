#!/usr/bin/env python3
"""The daily archive run: cut then sweep full programs, seal quiet done quick programs, archive sealed heads and cuts.

    oc.sh archive_daily                         dry run: show sweeps, cuts, quick seals and sealed archives
    oc.sh archive_daily --apply                 apply the cuts, seals and archives in one batch (never the sweep)
    oc.sh archive_daily --sweep-apply           also let each program's freeze sweep freeze what it matches
    oc.sh archive_daily --program "[ap:X]" …    only these programs (repeatable)
    oc.sh archive_daily --sealed-only           skip cuts and pending pieces; use --limit N for a smaller batch
    oc.sh archive_daily --export-only [--apply] only the archive step, e.g. after attended `oc.sh archive_cut --apply`

For each full program, first its cut (§6, `oc.sh archive_cut`): only ripe frozen roots move, read from the freeze
facts, never from a note (A-2). Then its freeze sweep (§7.3, `oc.sh freeze_sweep`), even after a held or failed plan:
a dry run unless --sweep-apply, whose summary is what is quiet and not frozen (G7); --apply alone never applies it.
Nothing frozen today can ripen today; the plan never sees this run's new freezes against its pre-sweep inventory.
A program is held only when its register, journal, live sessions or inventory cannot be read (A-3), and it moves
when at least --min-mib would.

The archive step runs once per run for the whole batch (§6.3, §4.8). A pending earlier-record Dock whose cut
receipts name frozen roots is exported after a refresh of its own (the cut's moves leave each moved root's former
sibling position in the daemon's cache until a full refresh, and the delete's fingerprint includes child order)
(`node.export` with `output_file` into the Manager Library's workflowy/ folder, verified, with the node count the cut
ledger expects), then comes the one `system.cache.refresh`, then `node.freeze.verify` of every frozen root in it, and
only when every answer is equal `node.delete` naming its verified export (`verified_export`); a changed or unknown
answer, or a daemon that does not know the verbs, deletes nothing. A piece whose earlier verified export was kept
(its delete refused, or its checkpoint failed) is exported again under the next free `-retry-N` name; the kept file is
never overwritten or removed. A Dock the old planner cut (no frozen root) keeps the old order and plain delete: the
refresh, export, delete. Then one `system.archives.list` names each file's state (dormant until the daemon's next
cache refresh has seen the Dock gone, then active).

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

import nexus_adapter
import oc_archive_alerts as alerts
import oc_archive_cut as cut
import oc_freeze
import oc_freeze_sweep
from oc_archive_inventory import InventoryIncomplete
import oc_meta
from workflowy_invocation import tool_error_code
from oc_archive_sealed import archive_batch
import oc_receipt
from oc_seal import SealClient as Workflowy

MIB = 1024 * 1024


def report_dir():
    return cut.ledger_path().parent / "daily"


# @beacon[
#   id=oc-archive-daily@plan_holds,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Why an unattended run must not apply a plan: only the plan's own holds (§6.3, A-3), a fact it could not read: a daemon without the freeze verbs, an unreadable or partly malformed register, an unreadable journal, live sessions or a live socket that cannot be read, a failed freeze.verify, a parent cycle. Never a note, a keep list or a title.,
# ]
def plan_holds(plan):
    """Reasons an unattended run leaves this plan for a person; empty means clean."""
    return list(plan.get("holds") or [])


def pause_fact(pause):
    """Dan's pause on the notice's own terms (U03 §5.5) from Room's typed pause record: in force, or unanswerable."""
    from program_cards import since_day
    if pause.get("in_force") is True:
        return {"since": pause.get("since"), "by": pause.get("by") or "Dan", "confirmed": True,
                "why": "paused since " + since_day(pause.get("since"))}
    return {"since": None, "by": None, "confirmed": False,
            "why": f"paused as far as can be told: its pause block {pause.get('unknown')}"}


def short(text, n=60):
    text = text.split(" — ", 1)[0]
    return text if len(text) <= n else text[:n - 1] + "…"


WAIT_LABELS = {
    "window": "window",
    "verify": "verify",
    "contested": "contested",
    "pinned": "pinned",
    "live_socket": "live socket",
    "not_registered": "not registered",
    "mark_missing": "mark missing",
    "held": "held",
}


def waiting(plan):
    """{'roots', 'bytes', 'by': {class: roots}} of the frozen roots that stay, by their first typed reason code (G7)."""
    by = {}
    for entry in plan.get("stays") or ():
        codes = entry.get("reason_codes") or ()
        code = codes[0] if codes else None
        word = WAIT_LABELS.get(code, str(code) if code else "unknown")
        by[word] = by.get(word, 0) + 1
    return {"roots": len(plan.get("stays") or ()), "bytes": sum(e["bytes"] for e in plan.get("stays") or ()), "by": by}


def sweep_summary(data):
    """The sweep's per-program dry run (or apply) in a few fields: what is quiet and not frozen (G7)."""
    held = {}
    for match in data["matches"]:
        if match["gate"] is not None:
            word = re.match(r"[a-z ]+", match["gate"]).group().strip()
            held[word] = held.get(word, 0) + 1
    rules = {}
    for match in data["would_freeze"]:
        rules[match["rule"]] = rules.get(match["rule"], 0) + 1
    return {"apply": data["apply"], "would_freeze": len(data["would_freeze"]), "by_rule": rules, "held": held,
            "frozen": sum(1 for _, reply in data["applied"] if reply.get("success") is True),
            "problems": data["problems"][:3]}


# @beacon[
#   id=oc-archive-daily@run_sweep,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The daily's freeze sweep after a full program's plan and cut, including a held or failed plan: oc_freeze_sweep.sweep over the cut's original inventory, where moved roots are already frozen and gate themselves out. Dry run unless --sweep-apply (archive_daily --apply alone never applies it); its output goes to the program's log and its summary into the row.,
# ]
async def run_sweep(wf, program, root, rows, args, log):
    apply = bool(getattr(args, "sweep_apply", False))
    try:
        with redirect_stdout(log):
            data = await oc_freeze_sweep.sweep(wf, program, apply=apply, inventory=(root, rows))
            oc_freeze_sweep.print_sweep(data)
        return sweep_summary(data)
    except Exception as error:  # noqa: BLE001 - the sweep is a report or a reversible freeze; it never stops the cut
        return {"apply": apply, "error": f"{type(error).__name__}: {str(error)[:200]}"}


# @beacon[
#   id=oc-archive-daily@discover,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Every live unsealed program in one paged Room.programs read (include_sealed False, limit 500, never a kind filter so an UNKNOWN or unparseable root still reaches one_program, which asks Room.policy fresh); only a quick program is excluded. A page whose store, index or Workflowy coverage cannot be read is one named error row and no silent empty list.,
# ]
async def discover(wf, failures):
    """Find live unsealed programs through Room; an unreadable discovery is reported, never silently empty."""
    items, cursor = [], None
    with oc_meta.open_room() as room:
        while True:
            page = room.programs(include_sealed=False, limit=500, cursor=cursor)
            coverage, error = page.get("coverage") or {}, page.get("error") or {}
            if (page.get("ok") is not True or coverage.get("store") not in (None, "ok")
                    or coverage.get("index") not in (None, "ok")
                    or coverage.get("workflowy") in ("silent", "unknown")):
                detail = error.get("message") or error.get("code") or "unreadable coverage"
                failures.append({"program": None, "outcome": "error",
                                 "error": f"program discovery cannot be read: {detail}"})
                return []
            items.extend(page.get("items") or [])
            cursor = page.get("next_cursor") if page.get("has_more") else None
            if not cursor:
                break
    return [item["program"] for item in items if item.get("kind") != "quick" and item.get("program")]


# @beacon[
#   id=oc-archive-daily@one_program,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Plan and cut one full program before its sweep, so this run's new freezes never look like missing marks in the plan's earlier inventory. Room.policy(fresh) decides the program's kind and any typed root_policy_unparseable or stage_config_unparseable hold, Room.program carries Dan's pause, and Room's answer is what the notice reads; the typed recheck_kept_codes of a real cut are kept on the row. Sweep even after a held or failed plan; retain structured work days release and live-session facts. Cut only clean ripe material above the existing floor. Quick programs are never cut or swept; held and failed rows keep their size and exact reason.,
# ]
async def one_program(wf, program, args):
    """Plan and cut, then sweep even on a held or failed plan; keep the notice's structured facts (and Dan's pause)
    and the cut's typed recheck codes."""
    log, row = io.StringIO(), {"program": program}
    sweep_inventory = None
    try:
        with oc_meta.open_room() as room:
            policy = room.policy(program, fresh=True)
            program_answer = room.program(program)
        p_data, p_err = policy.get("data") or {}, policy.get("error") or {}
        p_code = p_data.get("policy_coverage") or p_data.get("policy_error_code") or p_err.get("code")
        with redirect_stdout(log):
            root, parent, rows, interface = await cut.read_program(wf, program)
        row["title"] = cut.title(root)
        if p_code in ("root_policy_unparseable", "stage_config_unparseable"):
            detail = p_data.get("policy_last_error") or p_err.get("message") or "malformed policy"
            misread = f"quick program records do not parse ({p_code}: {detail})"
            row.update(outcome="held", eligible=0, kept=0, holds=[misread],
                       hold_records=[alerts.hold_record("parse_error", misread)], moves=0)
            raise _Held
        if p_data.get("kind") == "quick":
            row.update(outcome="quick", eligible=0, kept=0, holds=[], moves=0)  # sealed and archived whole, never cut
            raise _Held
        prog_data = program_answer.get("data") if isinstance(program_answer.get("data"), dict) else {}
        if policy.get("ok") is not True and prog_data.get("kind") is None:
            detail = p_err.get("message") or p_err.get("code") or "the program cannot be read"
            message = f"live sessions unclear: {detail}"
            row.update(outcome="held", eligible=0, kept=0, holds=[message],
                       hold_records=[alerts.hold_record("live_sessions_unclear", message)], moves=0)
            raise _Held
        pause = prog_data.get("pause") or {}
        if pause.get("in_force") is True or pause.get("unknown"):   # Dan's own mark (§5.4, A4)
            row["paused"] = pause_fact(pause)
        sweep_inventory = (root, rows)
        facts = await cut.read_facts(wf, program, root, rows, interface)
        with redirect_stdout(log):
            plan = cut.plan_cut(root, rows, facts, interface=interface)
            plan["warnings"] = root.get("_read_warnings", []) + plan["warnings"]
            cut.print_plan(plan)
        row.update(eligible=plan["summary"]["eligible"]["bytes"], kept=plan["summary"]["kept"]["bytes"],
                   holds=plan_holds(plan), hold_records=list(plan.get("hold_records") or []),
                   moves=len(plan["program"]) + len(plan["working"]),
                   candidates=len(plan["candidates"]), waiting=waiting(plan), freeze_facts=plan.get("facts") or {})
        if row["holds"]:
            row["outcome"] = "held"
        elif not row["moves"] or row["eligible"] < args.min_mib * MIB:
            row["outcome"] = "nothing_to_cut"
        elif not args.apply:
            row["outcome"] = "would_cut"
        else:
            plan["recheck_kept_codes"] = []
            with redirect_stdout(log):
                receipt = await cut.apply_cut(wf, root, parent, plan, print_next=False)
            kept_codes = list(dict.fromkeys(plan.get("recheck_kept_codes") or ()))
            if kept_codes:
                row["recheck_kept_codes"] = kept_codes
            row.update(moved=receipt["moved"] if receipt else 0,
                       moved_bytes=receipt["bytes"] if receipt else 0, planned=row["moves"])
            if receipt:
                row.update(outcome="cut", dock=receipt["dock_ap"] or receipt["dock"])
            else:
                msg = "all planned frozen roots were kept by their recheck"
                row.update(outcome="held", holds=[msg],
                           hold_records=[alerts.hold_record("recheck_kept_all", msg)])
    except _Held:
        pass
    except (InventoryIncomplete, ValueError, RuntimeError, KeyError, OSError) as error:
        row.update(outcome="error", error=f"{type(error).__name__}: {str(error)[:300]}")
    if row.get("outcome") == "held":
        row["owner"] = alerts.owner_probe(program)
    if sweep_inventory is not None:
        row["sweep"] = await run_sweep(wf, program, *sweep_inventory, args, log)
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
        p = pending.setdefault(e["dock"], {**e, "nodes": 0, "moved": 0, "bytes": 0, "working_lane": 0, "frozen_roots": []})
        for key in ("nodes", "moved", "bytes", "working_lane"):
            p[key] += e.get(key, 0)
        p["frozen_roots"] = list(dict.fromkeys([*p["frozen_roots"], *(e.get("frozen_roots") or [])]))
        if e.get("dock_nodes"):
            p["dock_nodes"] = e["dock_nodes"]  # the newest whole-Dock count wins
    return list(pending.values())


def expected_nodes(p):
    """What the Dock's export must hold: its last live count, else the Dock plus every recorded move."""
    return p.get("dock_nodes") or 1 + p["nodes"] + (1 if p["working_lane"] else 0)


def retry_file(file, taken):
    """The file for a piece's fresh export when an earlier verified export of it is kept: ‹stem›-retry-N beside it,
    N the first number whose name `taken` does not claim (no file is ever overwritten)."""
    stem, dot, suffix = str(file).rpartition(".")
    stem, suffix = (stem, suffix) if dot else (str(file), "json")
    n = 1
    while taken(f"{stem}-retry-{n}.{suffix}"):
        n += 1
    return f"{stem}-retry-{n}.{suffix}"


# @beacon[
#   id=oc-archive-daily@export_pending,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The archive step (§6.3, §4.8), once per batch: Docks whose cut receipts name frozen roots are exported after a refresh of their own (a move leaves the moved root's former priority in the daemon's cache, and the §4.8 fingerprint includes child order; a refresh that joined an earlier download holds them), then the one witness refresh, freeze.verify of every frozen root in each (oc_freeze.check_frozen) and the delete naming its verified export (oc_freeze.archive_delete); a changed or unknown answer or a daemon without the verbs deletes nothing. A kept verified export of a still-pending piece is never touched: the piece exports again as -retry-N. A Dock the old planner cut keeps refresh, export, plain delete. The sealed heads' post-refresh pass and one archive listing follow.,
# ]
async def export_pending(wf, apply, *, include_cuts=True, after_refresh=None):
    """Archive pending cuts and run an optional staged-head pass before the single archive listing.

    Docks holding frozen roots are exported from a freshly refreshed cache: the cut's own `node.move` calls leave each
    moved root's former sibling position in the daemon's cache until a full refresh, so an export taken before one
    records a child order Workflowy does not have, and the delete's fingerprint (§4.7, child order included) can
    never match the live Dock (the refusal of November 30, [ap:OQUIUQ]). The refresh after the export stays the
    witness (§6.3). An earlier verified export of a still-pending Dock that the ledger recorded is kept as it is; the
    piece is exported again under the next free `-retry-N` name and its delete names that file."""
    events = cut.ledger_read() if include_cuts else []
    pending = pending_cuts(events)
    rows = []
    if not pending and after_refresh is None:
        return rows, {}
    if not apply:
        return [{"dock": p.get("dock_ap") or p["dock"], "program": p["program"], "file": p["file"],
                 "outcome": "pending", "bytes": p["bytes"]} for p in pending], {}

    def local_path(file):
        return Path(cut.oc_history_settings.load().library_dir) / "workflowy" / Path(str(file).replace("\\", "/")).name

    def local_of(p):
        return local_path(p["file"])

    async def export_one(p):
        """One Dock's verified export with the count its ledger expects → (row, True when it may go on)."""
        dock, row = p["dock"], {"dock": p.get("dock_ap") or p["dock"], "program": p["program"], "file": p["file"],
                                "bytes": p["bytes"]}
        rows.append(row)
        kept = []
        if local_of(p).exists():
            kept = [f for f in dict.fromkeys(e["file"] for e in events if e.get("event") == "exported"
                                             and e.get("dock") == dock and e.get("file")) if local_path(f).exists()]
            if p["file"] not in kept:  # not this ledger's own verified export of this Dock: never touched
                row.update(outcome="held", why=f"{local_of(p).name} already exists; never overwritten")
                return row, False
            p["file"] = retry_file(p["file"], lambda f: os.path.lexists(local_path(f)))
            row.update(file=p["file"], retained=kept)
        expected, local = expected_nodes(p), local_of(p)
        try:
            ack = await cut.jcall(wf, "node", "export", {"node_handle": dock, "output_file": p["file"],
                                                          "archive_name": p["name"]})
        except RuntimeError as error:
            if tool_error_code(error) == "not_found":
                cut.ledger_append({"event": "gone", "dock": dock, "why": str(error)[:200]})
                row.update(outcome="gone", why="the Dock no longer exists; nothing to archive")
            else:
                row.update(outcome="export_failed", why=str(error)[:300])
            return row, False
        count = ack.get("node_count")
        if count == 1 and expected > 1:
            row.update(outcome="held", why="the export holds only the Dock: the cache has not caught up; retried next run")
            local.unlink(missing_ok=True)
            return row, False
        if ack.get("verified") is not True or count != expected:
            if isinstance(count, int) and count < expected:
                local.unlink(missing_ok=True)  # our own short file from a stale cache; the next run retries
                why = f"exported {count} of {expected} nodes (stale cache); file removed, retried next run"
            else:
                why = f"verified={ack.get('verified')}, {count} nodes where the ledger expects {expected}; kept, not deleted"
            cut.ledger_append({"event": "export_held", "dock": dock, "file": p["file"], "why": why})
            row.update(outcome="held", why=why)
            return row, False
        cut.ledger_append({"event": "exported", "dock": dock, "file": p["file"], "nodes": count,
                           "bytes_written": ack.get("bytes_written"), "nodes_sha256": ack.get("nodes_sha256"),
                           **({"retained": kept} if kept else {})})
        row.update(nodes=count, bytes_written=ack.get("bytes_written"))
        return row, True

    async def delete_one(p, row, export=None):
        try:
            await oc_freeze.archive_delete(wf, p["dock"], export=export)
        except oc_freeze.ArchiveRefused as error:
            row.update(outcome="exported_not_deleted", why=f"{error}; nothing deleted, the verified file is kept")
            return
        except RuntimeError as error:
            row.update(outcome="exported_not_deleted", why=str(error)[:300])
            return
        cut.ledger_append({"event": "deleted", "dock": p["dock"], "file": p["file"]})
        row["outcome"] = "archived"

    staged = []  # Docks holding frozen roots: exported before the refresh, verified and deleted after it (§4.7)
    frozen = [p for p in pending if p.get("frozen_roots")]
    if frozen:  # Workflowy's own order for what the cuts moved, before their exports (see the docstring)
        try:
            before = await cut.jcall(wf, "system", "cache.refresh", {})
        except (RuntimeError, ValueError) as error:
            return [{"outcome": "refresh_failed", "error": str(error)[:300], "pending": len(pending)}, *rows], {}
        if before.get("deduplicated"):
            for p in frozen:
                rows.append({"dock": p.get("dock_ap") or p["dock"], "program": p["program"], "file": p["file"],
                             "bytes": p["bytes"], "outcome": "held",
                             "why": "the cache refresh before the export joined an earlier download, so the cache "
                                    "may not hold the order the cut's moves left; nothing exported, retried next run"})
            frozen = []
    for p in frozen:
        row, ok = await export_one(p)
        if ok:
            staged.append((p, row))
    try:
        refresh = await cut.jcall(wf, "system", "cache.refresh", {})
    except (RuntimeError, ValueError) as error:
        for p, row in staged:
            local_of(p).unlink(missing_ok=True)  # our own export: the next run exports again
            row.update(outcome="held", why="cache refresh failed; own export removed, retried next run")
        return [{"outcome": "refresh_failed", "error": str(error)[:300], "pending": len(pending)}, *rows], {}
    for p in [p for p in pending if not p.get("frozen_roots")]:  # the old planner's cuts: no frozen root, as before
        row, ok = await export_one(p)
        if ok:
            await delete_one(p, row)
    for p, row in staged:
        why = None
        if refresh.get("deduplicated"):
            why = "the cache refresh joined an earlier download, so it is no witness after the export"
        else:
            try:
                records = nexus_adapter.read_archive_export(local_of(p)).nodes
                await oc_freeze.check_frozen(wf, set(p["frozen_roots"]) | oc_freeze.marked_ids(records))
            except oc_freeze.ArchiveRefused as error:
                why = str(error)
            except (OSError, ValueError, AttributeError) as error:
                why = f"the verified file cannot be read for its frozen roots ({str(error)[:120]})"
        if why:
            local_of(p).unlink(missing_ok=True)
            cut.ledger_append({"event": "export_held", "dock": p["dock"], "file": p["file"], "why": why})
            row.update(outcome="held", why=f"{why}; nothing deleted, own export removed, retried next run")
            continue
        await delete_one(p, row, export=p["file"])
    if after_refresh is not None:
        await after_refresh(refresh)
    from workflowy_read import archive_states
    states = await archive_states(wf)
    for row in rows:
        if row.get("file"):
            row["state"] = states.get(Path(row["file"].replace("\\", "/")).name)
    return rows, states


def mib(n):
    return f"{(n or 0) / MIB:.1f} MiB"


# @beacon[
#   id=oc-archive-daily@line_for,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One program's daily line (G7): what moved or would move (ripe frozen roots), a hold with the named fact it could not read, the frozen roots still waiting by reason, and the sweep's summary (what is quiet and not frozen); the owner when held; Dan's pause when it holds the program (⏸ paused since …, no seal offered).,
# ]
def line_for(row):
    name = f"{short(row.get('title') or '')} {row.get('program') or 'program discovery'}".strip()
    out = row["outcome"]
    if out == "cut":
        text = f"cut {row['moved']} of {row['planned']} ripe frozen roots, {mib(row['moved_bytes'])} → {row['dock']}"
    elif out == "would_cut":
        text = f"would cut {row['moves']} ripe frozen roots, {mib(row['eligible'])}"
    elif out == "nothing_to_cut":
        text = f"nothing to cut ({mib(row['eligible'])} ripe)"
    elif out == "quick":
        text = "a quick program whose records parse: sealed and archived whole when done, never cut"
    elif out == "held":
        size = f"{mib(row['tree_bytes'])} in Workflowy, " if row.get("tree_bytes") is not None else ""
        text = f"held ({size}{mib(row['eligible'])} eligible): " + "; ".join(row["holds"])
    else:
        size = f" ({mib(row['tree_bytes'])} in Workflowy)" if row.get("tree_bytes") is not None else ""
        text = f"error{size}: " + row.get("error", "")
    wait = row.get("waiting") or {}
    if wait.get("roots"):
        text += (f" · {wait['roots']} frozen roots waiting ({mib(wait['bytes'])}: "
                 + ", ".join(f"{k} ×{v}" for k, v in sorted(wait["by"].items())) + ")")
    sweep = row.get("sweep") or {}
    if sweep.get("error"):
        text += f" · sweep failed: {sweep['error']}"
    elif sweep:
        verb = "froze" if sweep.get("apply") else "would freeze"
        count = sweep.get("frozen") if sweep.get("apply") else sweep.get("would_freeze")
        text += (f" · sweep: {verb} {count}"
                 + (" (" + ", ".join(f"{k} ×{v}" for k, v in sorted(sweep["by_rule"].items())) + ")" if sweep.get("by_rule") else "")
                 + (", held " + ", ".join(f"{k} ×{v}" for k, v in sorted(sweep["held"].items())) if sweep.get("held") else ""))
    if row.get("owner"):
        text += f" · {alerts.owner_short(row['owner'])}"
    if row.get("paused"):
        text += f" · ⏸ {row['paused']['why']} (Dan's: no seal is offered)"
    return f"📦 {name} · {text}"


def export_line(row):
    if row["outcome"] == "refresh_failed":
        return f"🗄️ archive step stopped: cache.refresh failed ({row['error']}); {row['pending']} cuts stay pending"
    text = {"archived": f"archived {row.get('nodes')} nodes → {Path(row['file'].replace(chr(92), '/')).name} "
                        f"({row.get('state') or 'state unknown'})",
            "pending": f"pending export, {mib(row.get('bytes'))} → {Path(row['file'].replace(chr(92), '/')).name}"
            }.get(row["outcome"], f"{row['outcome']}: {row.get('why', '')}")
    if row.get("retained"):  # an earlier verified export of this piece, kept as it was
        text += " · kept " + ", ".join(Path(f.replace(chr(92), '/')).name for f in row["retained"])
    return f"🗄️ {row['dock']} ({row['program']}) · {text}"


# @beacon[
#   id=oc-archive-daily@daily,
#   slice_labels=opc-basic,opc-archive,opc-history,
#   kind=ast,
#   comment=The daily archive batch over one Workflowy HTTP client (the seal's, so large subtree reads stay complete): discover the unsealed programs through Room, run one_program for each (Room policy and pause, plan and cut, then the freeze sweep), then archive_batch (seal quiet done quick programs, stage sealed roots) with export_pending as its archive step; write the archive-daily-receipt/1 report and print one summary line. Under --json the report path goes out as a Contract C receipt, in the caller's --receipt-file when one is named.,
# ]
async def daily(args):
    """Use the seal's stdlib transport for the whole batch, without the SDK's 16 MiB SSE event cap."""
    started = datetime.now(timezone.utc)
    report = {"schema": "archive-daily-receipt/1", "started": started.isoformat(), "apply": args.apply,
              "min_mib": args.min_mib, "programs": [], "archives": [],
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
    if getattr(args, "json", False):
        outcome = "ok" if (args.apply or getattr(args, "sweep_apply", False)) else "dry_run"
        oc_receipt.emit_receipt(outcome, report={"path": str(path.resolve())},
                                receipt_file=getattr(args, "receipt_file", None))
    return 0


# @beacon[
#   id=oc-archive-daily@main,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The daily archive command is dry run by default. Apply shares the cut lock and one refresh across pending pieces and staged sealed heads; the post-cut freeze sweep has its own switch, --sweep-apply, which --apply never implies. The sealed-only and limit flags also allow a focused run, and --json emits one trailing Contract C receipt carrying report.path or failure/lock status.,
# ]
def main(argv=None):
    """Run the archive preview or apply it under the existing cut lock."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="apply cuts, quick seals and archives (default: dry run); "
                        "never the freeze sweep")
    parser.add_argument("--sweep-apply", action="store_true",
                         help="let each full program's freeze sweep (oc.sh freeze_sweep) freeze what it matches after its "
                              "plan and cut; without it the sweep is a dry run, whatever --apply says")
    parser.add_argument("--program", action="append", metavar="HANDLE", help="only this program (repeatable)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export-only", action="store_true", help="only the archive step for pending cuts")
    mode.add_argument("--sealed-only", action="store_true", help="only quick seals and sealed program archives")
    parser.add_argument("--limit", type=int, metavar="N", help="at most N quick seals and N sealed head exports")
    parser.add_argument("--min-mib", type=float, default=1.0, help="smallest cut worth a piece, in MiB (default 1)")
    parser.add_argument("--json", action="store_true",
                        help="emit one compact Contract C JSON receipt as the last line of stdout")
    parser.add_argument("--receipt-file", type=Path, help=argparse.SUPPRESS)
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
                msg = "another archive run holds the lock; nothing done"
                print(f"archive_daily: {msg}", file=sys.stderr, flush=True)
                if args.json:
                    oc_receipt.emit_receipt("not_run", error=oc_receipt.make_error("operation_failed", msg),
                                            receipt_file=args.receipt_file)
                return 2
            return asyncio.run(daily(args))
    except (ValueError, RuntimeError, KeyError, OSError) as error:
        print(f"archive_daily: {error}", file=sys.stderr, flush=True)
        if args.json:
            oc_receipt.emit_receipt("failed", error=oc_receipt.make_error(error), receipt_file=args.receipt_file)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
