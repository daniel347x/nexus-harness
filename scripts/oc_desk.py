"""Dan's Desk: one fresh seat per batch, committed stamped rulings and cards.

Commands accept (args, cfg), returning §10's exit code. External boundaries are
keyword-injectable for tests: start_seat, caller_details, steer, ingest,
and the conversation feed (memory.manager_turns) that each run's first message carries.
No command has a shadow default. Only an explicit --dry-run suppresses a run or
ruling; run's dry run writes nothing at all.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory import config, desk_records as records, formats, ids as memory_ids, manager_turns, seats, store
import claude_crunch
from oc_export_git import proc_start_time
from engine.desk import Desk, OfferWithdrawn, mirror_mail, process_alive
from engine.dk import Docket
from engine.msg import Mail, MailNotLive
from engine.msg.vocab import parse_recipient
from engine.seats import Seats
from engine.store import Store

REPO = Path(__file__).resolve().parent.parent
DESK_PERMISSION = "[ap:9CZAZP]"


def emit(value, args):
    if getattr(args, "json", False) or isinstance(value, dict):
        print(json.dumps(value, ensure_ascii=False))
    else:
        print(value)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        os.replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def git(nexus, *args, check=True, binary=False, input_bytes=None):
    result = subprocess.run(
        ["git", "-C", str(nexus), "-c", "core.quotepath=false", *args],
        input=input_bytes, capture_output=True, text=not binary, timeout=120)
    if check and result.returncode:
        stderr = result.stderr.decode("utf-8", "replace") if binary else result.stderr
        raise RuntimeError(stderr.strip() or "nexus-data Git read failed")
    return result.stdout


def run_dir(cfg, run):
    return Path(cfg["state_dir"]) / "desk/runs" / run


# @beacon[
#   id=opc-memory@desk_target_of,
#   slice_labels=opc-memory,opc-desk-delivery,opc-addressing,
#   kind=ast,
#   comment=Parses an inbox item's reply/program/sid/socket syntax with precedence role: > socket:[ap:S] > session:<sid> > program:[ap:P], preserving socket: discriminators and optional fallback_program without executing the reply string.,
# ]
def target_of(item):
    """Normalize the inbox's address syntax without executing its command text.
    Precedence: role: > socket:[ap:S] (carrying fallback_program) > session:<sid> (carrying fallback_program) > program:[ap:P]."""
    reply = str(item.get("reply") or "").strip()
    prog_raw = str(item.get("program") or "").strip()
    sock_field = str(item.get("socket") or "").strip() or None
    sid_field = str(item.get("sid") or "").strip() or None

    # 1. Role targets first
    if reply.lower().startswith("role:") or prog_raw.lower().startswith("role:"):
        role = (reply if reply.lower().startswith("role:") else prog_raw).split(":", 1)[1].strip().lower()
        return {"role": role}
    if re.search(r"→\s*(?:role:)?allocator\b", reply):
        return {"role": "allocator"}

    steer_prog = steer_sid = steer_sock = steer_fb = None
    if "steer" in reply:
        words = shlex.split(reply)
        if "--manager" in words:
            idx = words.index("--manager")
            return {"role": words[idx + 1].lower() if idx + 1 < len(words) else "manager"}
        for flag in ("--sid", "--socket", "--fallback-program"):
            if flag in words and words.index(flag) + 1 < len(words):
                val = words[words.index(flag) + 1]
                if flag == "--sid":
                    steer_sid = val
                elif flag == "--socket":
                    steer_sock = val
                else:
                    steer_fb = val
        start = next((i for i, w in enumerate(words) if w == "steer"), -1)
        for w in words[start + 1:]:
            if w.lower().startswith("socket:"):
                steer_sock = w.split(":", 1)[1]
                break
            if w.lower().startswith("program:"):
                steer_prog = w.split(":", 1)[1]
                break
            if re.fullmatch(r"\[ap:[A-Z0-9]+\]", w, re.I):
                steer_prog = w
                break

    item_prog = prog_raw.split(":", 1)[1].strip() if prog_raw.lower().startswith("program:") else (prog_raw or None)
    fb_prog = item_prog or steer_prog or steer_fb

    # 2. socket:[ap:S] (precedence over session:/program:; preserves fallback_program)
    if reply.lower().startswith("socket:"):
        sock = reply.split(":", 1)[1].strip()
        out = {"target": f"socket:{sock}", "sid": None, "socket": sock}
        if fb_prog and fb_prog.upper() != sock.upper():
            out["fallback_program"] = fb_prog
        return out
    if steer_sock:
        out = {"target": f"socket:{steer_sock}", "sid": None, "socket": steer_sock}
        if fb_prog and fb_prog.upper() != steer_sock.upper():
            out["fallback_program"] = fb_prog
        return out
    if sock_field:
        sock = sock_field.split(":", 1)[1].strip() if sock_field.lower().startswith("socket:") else sock_field
        out = {"target": f"socket:{sock}", "sid": None, "socket": sock}
        if fb_prog and fb_prog.upper() != sock.upper():
            out["fallback_program"] = fb_prog
        return out

    # 3. session:<sid> / legacy --sid (preserves fallback_program)
    if reply.lower().startswith("session:"):
        sid = reply.split(":", 1)[1].strip()
        out = {"target": f"session:{sid}", "sid": sid, "socket": None}
        if fb_prog:
            out["fallback_program"] = fb_prog
        return out
    if steer_sid:
        return {"target": steer_prog or item_prog, "sid": steer_sid, "socket": None}
    if sid_field:
        out = {"target": f"session:{sid_field}", "sid": sid_field, "socket": None}
        if fb_prog:
            out["fallback_program"] = fb_prog
        return out

    # 4. program:[ap:P] / bare handle
    if reply.lower().startswith("program:"):
        prog = reply.split(":", 1)[1].strip()
        return {"target": prog, "sid": None, "socket": None}
    return {"target": item_prog or steer_prog, "sid": None, "socket": None}


def _desk_accepts_role(item, address) -> bool:
    """Only the allocator's own notice (sender_kind == 'allocator', role == 'allocator') may be taken by the Desk
    under a role: address; non-allocator messages addressed to role:allocator and all other roles stay with the Manager."""
    return address.get("role") == "allocator" and item.get("sender_kind") == "allocator"


def load_batch(args):
    """Read a typed batch or one hand-authored item, using the literal prose reader for the latter."""
    if args.batch_file:
        batch = read_json(args.batch_file)
    elif args.batch:
        import oc_inbox_agent
        batch = records.batch_from_inbox(args.batch, oc_inbox_agent.read_log(journal=False))
    else:
        if not args.program:
            raise ValueError("--item-file requires --program")
        at = records.iso()
        ident = "H" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        from oc_common import read_text_source
        try:
            item_text = read_text_source(args.item_file, strip=False, allow_empty=True)
        except SystemExit as error:
            raise ValueError(f"--item-file {args.item_file}: {error}") from None
        batch = {"format": "desk-batch/1", "batch": ident, "source": "hand", "made_at": at,
                 "items": [{"ref": ident + ".1", "text": item_text,
                            "program": args.program, "sender": getattr(args, "from_") or "terminal",
                            "at": at}]}
    if not isinstance(batch, dict) or not isinstance(batch.get("items"), list):
        raise ValueError("desk-batch/1 requires a mapping with an items list")
    if any(not isinstance(item, dict) for item in batch["items"]):
        raise ValueError("each batch item must be a mapping")
    return formats.validate_desk_batch(batch)


FEED_HEAD = ("# Context for your judgment\n"
             "Text only: Dan's words and the Manager's replies, no tool calls; other messages show only who sent "
             "them. Read it for what is in flight and how Dan wants things handled today, his mood included. It is "
             "context, not evidence: a quotation you cite still comes through `oc.sh mem` (search or verify). More: "
             "`oc.sh desk conversation --chars 200000 --sessions 3`, or `--program \"[ap:X]\"`.")


def conversation_feed(cfg, programs):
    """The Desk's default run input (manager_turns.desk_feed); never raises."""
    return manager_turns.desk_feed(programs, cfg=cfg)


def batch_programs(batch):
    """The batch's programs, in its order, for the per-program part of the feed."""
    return [item.get("program") or target_of(item).get("target") for item in batch["items"]
            if not target_of(item).get("role")]


DESK_PAGE_READ_S = 30


def desk_page_text(cfg):
    """The Desk page's note, verbatim, for the first message; None when it cannot be read within DESK_PAGE_READ_S."""
    handle = cfg.get("workflowy", {}).get("desk_page")
    if not handle:
        return None
    import oc_common

    async def work():
        async with oc_common.WorkflowyHTTP() as wf:
            return await wf.call("node", "read", {"node_handle": handle, "max_lines": 0})
    try:
        text = oc_common.run_bounded(work, DESK_PAGE_READ_S)
    except Exception:  # noqa: BLE001 — the message then carries the loud not-carried notice instead
        return None
    envelope = oc_common.note_json(text) or {}
    if not isinstance(text, str) or envelope.get("error") or envelope.get("success") is False:
        return None
    return text.partition("\n")[2].strip() or None


# @beacon[
#   id=opc-memory@desk_first_message,
#   slice_labels=opc-memory,opc-desk-delivery,
#   kind=ast,
#   comment=Composes every Desk run's first message: identity and run commands; the permission page and the Desk page (workflowy.desk_page: Dan's standing instructions; their content lives only on that page, and its note is carried verbatim into this message so no run decides without it, or a loud notice when it could not be read); each accepted item with its program's bar and Grill Me mode; the horizon path; then the conversation feed.,
# ]
def first_message(batch, run, label, path, cfg, modes, session, feed=None, desk_page=None):
    page_handle = cfg.get("workflowy", {}).get("desk_page")
    if desk_page:
        page_block = [f"## THE DESK PAGE {page_handle}, verbatim: Dan's standing instructions. Read all of it before you"
                      " decide anything; its first section binds every item on the Engine Room Destination and"
                      " Destination 2.", "", desk_page, "", "## End of the Desk page", ""]
    else:
        page_block = [f"⚠️ THE DESK PAGE {page_handle} COULD NOT BE CARRIED INTO THIS MESSAGE. node.read it yourself"
                      " before anything else; until you have read it, rule nothing on the Engine Room Destination or"
                      " Destination 2.", ""]
    lines = [f"You are the Desk (session {session}), working one batch.",
             f"Run: {run} · label: {label} · folder: {path}",
             f"Your own id for helper --parent-seat: {session}",
             f"Working pages for helper sockets: {cfg.get('workflowy', {}).get('working_parent')}",
             f"Permission page: {cfg.get('workflowy', {}).get('permission_page')}",
             f"Desk page: {cfg.get('workflowy', {}).get('desk_page')} · Dan's standing instructions; read it before"
             " you decide anything",
             f"Batch: {batch.get('batch')} · source: {batch.get('source', 'hand')}",
             "Open cards first: oc.sh desk cards --open --json",
             f"Rule: oc.sh desk rule --run {run} --file drafts/1.yaml",
             f"Grill Me: oc.sh desk ask-proxy --run {run} --round-file rounds/round-1.yaml",
             f"Finish: oc.sh desk finish --run {run}", ""] + page_block
    for item in batch["items"]:
        address = target_of(item)
        if address.get("role") and not _desk_accepts_role(item, address):
            continue
        mode = records.mode_for(modes, item.get("program"))
        prog_line = f"role:{address['role']}" if address.get("role") else (item.get("program") or address.get("target"))
        lines += [f"## {item['ref']} · {item.get('sender') or 'sender not supplied'}",
                  f"Program: {prog_line}",
                  f"Bar: {','.join(map(str, mode['bar']))} · Grill Me: {mode['grill']}",
                  "Pass this bar explicitly as --bar in every decision search.",
                  json.dumps(item, ensure_ascii=False), ""]
    horizon = Path(cfg["nexus_data"]) / "memory/horizon.md"
    lines.append(f"Horizon: {horizon}" if horizon.exists() else "Horizon is not present yet; omit it.")
    if feed:
        lines += ["", FEED_HEAD, "", feed]
    return "\n".join(lines)


def caller_allowed(run=None, *, caller_details=None, categories=("desk", "manager", "terminal")):
    details = (caller_details or seats.caller_details)()
    category = details["category"]
    if category not in categories:
        return f"caller category {category} may not write Desk records"
    if run and category == "desk" and details.get("run") != run:
        return "a Desk may write only its own run"
    return None


@contextlib.contextmanager
def _open_live_desk(cfg, *, read_only: bool = False, desk=None):
    """Open the one Desk a live command may use, refusing before the cutover flip (exit 75).

    A caller-supplied Desk is checked and left open; otherwise a read-only or writable Desk is opened from
    cfg["engine_store_path"] and closed here. A writable Desk carries the one Mail it writes through, with the Desk
    mirror wired, so a ruling's rows and its message commit in one transaction. A missing store file is a plain
    StoreError, never a second gate.
    """
    if desk is not None:
        desk.require_live()
        yield desk
        return
    if read_only:
        d = Desk.reader(cfg.get("engine_store_path"))
        try:
            d.require_live()
            yield d
        finally:
            d.close()
        return
    d = Desk.open(cfg.get("engine_store_path"))
    try:
        d.require_live()
        Mail.ensure(d.store)
        d.mail = Mail(d.store, Seats(d.store), desk_mirror=mirror_mail)
        yield d
    finally:
        d.close()


def _open_docket_and_mail(d):
    """Compose the one Docket and Mail over a writable Desk's store, ensuring both schemas first."""
    Mail.ensure(d.store)
    Docket.ensure(d.store)
    mail = getattr(d, "mail", None) or Mail(d.store, Seats(d.store), desk_mirror=mirror_mail)
    return Docket(d.store, mail=mail, desk=d), mail


def _offer_spec(args) -> dict | None:
    """Validate and return the engine offer triple from CLI args, or None for a hand-started run."""
    token = getattr(args, "offer_token", None)
    role = getattr(args, "offer_role", None)
    bid = getattr(args, "offer_batch", None)
    if token is None and role is None and bid is None:
        return None
    if not (token and role and bid):
        raise ValueError("offer flags require all three: --offer-token, --offer-role, --offer-batch")
    return {"role": role, "batch": bid, "token": token}


def _desk_run_items_view(run_items, *, none_accepted: bool = False) -> list[dict]:
    out = []
    for item in run_items:
        accepted = False if none_accepted else bool(item.get("accepted"))
        entry = {"ref": item["ref"], "accepted": accepted}
        if not accepted:
            why = item.get("why") or item.get("unaccepted_why") or (
                "no offered items accepted" if none_accepted else None)
            if why:
                entry["why"] = why
        out.append(entry)
    return out


def _desk_run_record(row: dict, run_items, reply_lines, *, none_accepted: bool = False) -> dict:
    rec = {
        "format": "desk-run/1",
        "run": row["run_id"],
        "desk": row["desk_label"],
        "session": row.get("desk_session"),
        "state": row["state"],
        "batch": row.get("batch_id"),
        "items": _desk_run_items_view(run_items, none_accepted=none_accepted),
        "reply_lines": [] if none_accepted else list(reply_lines),
        "desk_session": row.get("desk_session"),
    }
    if row.get("why") is not None:
        rec["why"] = row["why"]
    return rec


# @beacon[
#   id=opc-memory@desk_run,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Starts one Desk batch on engine.desk inside the exact live gate: loads modes and the conversation feed, allocates the Desk label in the database, creates the run and every item payload, preallocates offered-run session and first-input ids, runs offer CAS (offering to claimed to accepted or released) on the engine store, and keeps only drafts/rounds scratch on disk (never run.json or cards.json). Every --json exit prints one canonical desk-run/1 record (format, run, desk, session, state, batch, item ref/accepted/why, reply_lines, desk_session, why), and a late launcher receipt records its session without moving a run that already left starting. W3-A P3 composes the Docket over the same store and opens or reuses one D- decision per accepted item in the same write as the run.,
# ]
def cmd_run(args, cfg, *, start_seat=None, caller_details=None, conversation=None,
            engine_store=None, new_execution_id=None, desk=None):
    """Start one Desk batch on engine.desk; the database is the only run record."""
    if desk is None and engine_store is not None:
        desk = Desk(engine_store)
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        if reason := caller_allowed(caller_details=caller_details,
                                    categories=("terminal", "manager", "desk", "other")):
            print("REFUSED: " + reason)
            return 1
        offer_in = _offer_spec(args)
        batch = load_batch(args)
        modes = d.get_modes()
        feed = (conversation or conversation_feed)(cfg, batch_programs(batch))
        run_items = []
        for item in batch["items"]:
            target = target_of(item)
            if target.get("role") and not _desk_accepts_role(item, target):
                why = f"role target ({target['role']}): answered by the Manager as before"
                run_items.append({**item, "accepted": False, "why": why, "unaccepted_why": why})
            else:
                run_items.append({**item, "accepted": True})
        if args.dry_run:
            run = "DK-… (dry run)"
            label = "Desk-NNN (dry run)"
            print(first_message(batch, run, label, run_dir(cfg, run), cfg, modes, "cc-… (dry run)", feed,
                                desk_page=desk_page_text(cfg)))
            return 0
        if offer_in is not None and not any(item["accepted"] for item in run_items):
            emit({"format": "desk-run/1", "run": None, "desk": None, "session": None,
                  "state": "none accepted", "batch": batch.get("batch"),
                  "items": _desk_run_items_view(run_items), "reply_lines": [], "desk_session": None}, args)
            return 0
        docket, _mail = _open_docket_and_mail(d)
        label = d.allocate_desk_label()
        run_id = memory_ids.format_run_id("DK", datetime.now(timezone.utc))
        # A second launch in the same UTC second gets the next UTC second-shaped id.
        while run_dir(cfg, run_id).exists() or d.store.read("SELECT 1 FROM desk_runs WHERE run_id=?", (run_id,)):
            minted = memory_ids.parse_id(run_id, expected_kind="DK")
            stamp = datetime.strptime(minted.day + minted.seq_str, "%Y%m%d%H%M%S").replace(
                tzinfo=timezone.utc).timestamp() + 1
            run_id = memory_ids.format_run_id("DK", datetime.fromtimestamp(stamp, timezone.utc))
        path = run_dir(cfg, run_id)
        for child in ("drafts", "rounds"):
            (path / child).mkdir(parents=True, exist_ok=True)
        write_json(path / "batch.json", batch)
        (path / "conversation.md").write_text(feed + "\n", encoding="utf-8")   # what the Desk saw, on record
        eid = first_input_uuid = offer = None
        if offer_in is not None:
            if new_execution_id is None:
                eid, first_input_uuid = seats.new_input_ids(cfg["seats"]["desk"].get("agent"))
            else:
                eid = new_execution_id()
                first_input_uuid = str(uuid.uuid4())
            offer = {**offer_in, "run": run_id}
        d.create_run(
            run_id, desk_label=label, batch_id=batch.get("batch"), items=run_items, state="starting",
            desk_session=eid, offer=offer, first_input_uuid=first_input_uuid,
            creator_pid=os.getpid(), creator_start_ticks=str(proc_start_time(os.getpid())),
            mode_by_program={str(item.get("program")): records.mode_for(modes, item.get("program"))
                             for item in batch["items"]},
            docket=docket,
        )
        reply_lines = [f"{item['ref']} (noted)" for item in run_items if item["accepted"]]
        if offer is not None:
            from engine.seats import batch as seats_batch
            claimed = seats_batch.claim_offer(
                d.store, role=offer["role"], batch_id=offer["batch"], token=offer["token"],
                run=run_id, label=label, session=eid, first_input_uuid=first_input_uuid,
                accepted_refs=[item["ref"] for item in run_items if item["accepted"]],
            )
            if claimed is not True:
                why = ("offer claim failed: batch moved before launch" if claimed is False
                       else "no offered items accepted")
                row = d.update_run_state(run_id, "withdrawn" if claimed is False else "none accepted", why=why)
                emit(_desk_run_record(row, run_items, reply_lines, none_accepted=(claimed == "none")), args)
                if not args.json and claimed is False:
                    print("WITHDRAWN: " + why, file=sys.stderr)
                return 1 if claimed is False else 0

        desk_page = desk_page_text(cfg)

        def with_id(seat_eid):
            d.update_run_state(run_id, "starting", desk_session=seat_eid, only_from=("starting",))
            return first_message(batch, run_id, label, path, cfg, modes, seat_eid, feed, desk_page=desk_page)

        launch_kwargs = {**cfg["seats"]["desk"], "extra_labels": {"run": run_id, "desk": label}}
        if offer is not None:
            launch_kwargs["new_execution_id"] = lambda: eid
            launch_kwargs["message_uuid"] = first_input_uuid
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                seat = (start_seat or seats.start_seat)("desk", path, with_id, **launch_kwargs)
        except Exception as error:
            from oc_claude import SeatError
            if not isinstance(error, SeatError):
                raise
            if offer is not None:
                from engine.seats import batch as seats_batch
                seats_batch.release_offer(d.store, role=offer["role"], batch_id=offer["batch"],
                                          token=offer["token"], run=run_id, why=str(error), exit_code=3)
            row = d.update_run_state(run_id, "failed", why=str(error))
            emit(_desk_run_record(row, run_items, reply_lines), args)
            return 3
        if offer is not None:
            from engine.seats import batch as seats_batch
            accepted = seats_batch.accept_offer(d.store, role=offer["role"], batch_id=offer["batch"],
                                                token=offer["token"], run=run_id)
            if accepted:
                row = d.update_run_state(run_id, "running", desk_session=seat["execution_id"],
                                         offer_accepted_at_ms=int(time.time() * 1000),
                                         only_from=("starting",))
            else:
                row = d.update_run_state(run_id, "withdrawn",
                                         why="offer was withdrawn before launch completed")
                emit(_desk_run_record(row, run_items, reply_lines), args)
                return 1
        else:
            row = d.update_run_state(run_id, "running", desk_session=seat["execution_id"],
                                     only_from=("starting",))
        emit(_desk_run_record(row, run_items, reply_lines), args)
        if not args.json:
            print("\n".join(reply_lines))
        return 0


def cmd_status(args, cfg, *, desk=None):
    """Read one Desk run and its deliveries from the mailbox (or the legacy-open list); a pre-cutover store reads the
    Desk ruling's delivery_state."""
    with _open_live_desk(cfg, read_only=True, desk=desk) as d:
        if getattr(args, "legacy_open", False):
            rows = d.legacy_open_deliveries()
            emit({"count": len(rows), "legacy_open": rows}, args)
            return 0
        with d.store.read_snapshot() as snap:
            has_msg = bool(snap.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"))
            if args.run is not None:
                rows = snap.read("SELECT * FROM desk_runs WHERE run_id=?", (args.run,))
                if not rows:
                    raise ValueError(f"Desk run not found: {args.run}")
                run_row = rows[0]
            else:
                rows = snap.read("SELECT * FROM desk_runs ORDER BY started_at_ms DESC, run_id DESC LIMIT 1")
                if not rows:
                    emit({"run": None, "items": [], "deliveries": [], "active_work": 0,
                          "legacy_open": d.legacy_open_deliveries()}, args)
                    return 0
                run_row = rows[0]
            run_id = run_row["run_id"]
            items = snap.read("SELECT * FROM desk_run_items WHERE run_id=? ORDER BY item_ref", (run_id,))
            if has_msg:
                deliveries = snap.read(
                    "SELECT * FROM msg_messages WHERE sender='desk' AND (about IN (SELECT ruling_id FROM desk_rulings"
                    " WHERE run_id=?) OR about=?) ORDER BY id", (run_id, f"run:{run_id}"))
                active_work = snap.read(
                    "SELECT COUNT(*) FROM msg_messages WHERE sender='desk' AND legacy=0"
                    " AND state IN ('pending','delivering','uncertain')")[0][0]
                legacy_open_count = snap.read(
                    "SELECT COUNT(*) FROM msg_messages WHERE sender='desk' AND legacy=1"
                    " AND state IN ('pending','delivering','uncertain','held')")[0][0]
            else:
                deliveries = []
                active_work = snap.read(
                    "SELECT COUNT(*) FROM desk_rulings WHERE legacy_imported=0"
                    " AND delivery_state IN ('pending','claimed','dispatched','uncertain')")[0][0]
                legacy_open_count = snap.read(
                    "SELECT COUNT(*) FROM desk_rulings WHERE legacy_imported=1"
                    " AND delivery_state IN ('pending','claimed','dispatched','uncertain','failed')")[0][0]
        emit({"run": dict(run_row), "items": [dict(r) for r in items],
              "deliveries": [dict(r) for r in deliveries], "active_work": active_work,
              "legacy_open_count": legacy_open_count}, args)
        return 0


INGEST_UNIT_PREFIX = "oc-desk-ingest-"


# @beacon[
#   id=opc-memory@desk_ingest_level5,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Starts level-5 memory ingest (oc.sh mem ingest --levels 5 --no-embed) as one detached child through oc_usage_wake._SPAWN with unit prefix oc-desk-ingest- and returns {started: unit} immediately without waiting.,
# ]
def ingest_level5(cfg, *, spawn=None, argv=None):
    """Start level-5 memory ingest as one detached child and return immediately (P4 S10.4)."""
    import oc_usage_wake
    import service_env
    unit = f"{INGEST_UNIT_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}"
    cmd = (list(argv) if argv is not None else
           ["bash", str(REPO / "scripts/oc.sh"), "mem", "ingest", "--levels", "5", "--no-embed"])
    (spawn or oc_usage_wake._SPAWN)(
        cmd,
        env=service_env.child_environment()[0], cwd=str(REPO),
        unit_prefix=INGEST_UNIT_PREFIX, unit_name=unit,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )
    return {"started": unit}


# @beacon[
#   id=opc-memory@desk_rule,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Issues one Desk ruling straight into engine.desk inside the exact live gate: a delivering outcome fails closed on a Mail authority that is not live before anything is validated or written, then validates the draft, reads the run and its accepted item payload from the database, evaluates quotes through the read-only memory reader, and lets Desk.commit_ruling allocate the DR id, compose the voice message with it and enqueue the one kind='ruling' message atomically inside the single (desk, msg) transaction (a withdrawn offer exits 1). The command reports sent pending when a message was created and none otherwise; no delivery seam runs after the commit. W3-A P3 supplies the Docket and Mail so commit_ruling binds the ruling's decision, carries the docket revision header, fences or supersedes pending instructions and updates a card's decider inside its one transaction. One detached level-5 ingest starts only when a new ruling was created.,
# ]
def cmd_rule(args, cfg, *, caller_details=None, steer_fn=None, ingest=None, spawn=None, db=None,
             attention=None, engine_store=None, seats=None, look_fn=None, standing_fn=None, desk=None):
    """Commit one ruling atomically in engine.desk with its Mail message, and start one ingest."""
    if desk is None and engine_store is not None:
        desk = Desk(engine_store)
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        draft = formats._load(Path(args.file).read_text(encoding="utf-8"))
        if isinstance(draft, dict) and draft.get("outcome") not in ("to-dan", "parked"):
            # A delivering ruling is a Mail write now: fail closed before validation or any row is written.
            d._mail().require_live()
        if reason := caller_allowed(args.run, caller_details=caller_details):
            print("REFUSED: " + reason)
            return 1
        reasons = records.validate_draft(draft)
        if reasons:
            print("\n".join("REFUSED: " + reason for reason in reasons))
            return 1
        with d.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM desk_runs WHERE run_id=?", (args.run,))
            if not rows:
                raise ValueError(f"Desk run not found: {args.run}")
            run = dict(rows[0])
            item_rows = snap.read("SELECT * FROM desk_run_items WHERE run_id=? AND item_ref=?",
                                  (run["run_id"], draft["item"]))
        if not item_rows or item_rows[0]["accepted"] != 1:
            print("REFUSED: item is not an accepted item of this run")
            return 1
        item = json.loads(item_rows[0]["item_payload_json"])
        modes = d.get_modes()
        modes["fresh_days"] = cfg.get("fresh_days", 30)
        effective_draft = {**draft, "program": item.get("program")}
        index = db if db is not None else store.open_reader(cfg)
        try:
            evaluation = records.evaluate(effective_draft, index, modes)
        finally:
            if db is None:
                index.close()
        if not evaluation.allowed:
            print("\n".join("REFUSED: " + reason for reason in evaluation.reasons))
            return 1
        outcome = draft["outcome"]
        addr = target_of(item)
        to_addr = f"role:{addr['role']}" if addr.get("role") else addr.get("target")
        to, voice = (("primary", "asks") if outcome == "to-manager" else
                     (to_addr, "writes" if outcome == "returned" else "rules, under " + DESK_PERMISSION))
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        placeholder_id = f"DR-{day}-NNN" if args.dry_run else None
        ruling_payload = records.build_ruling(
            draft, evaluation, item, ruling_id=placeholder_id, desk=run["desk_label"], run=run["run_id"],
            session=run.get("desk_session") or "starting", to=to, label=f"{run['desk_label']} {voice}")
        ruling_payload["grill"]["proxy_session"] = run.get("proxy_session")
        priority = (attention or records.desk_attention)(draft, item, evaluation)
        if priority is None:
            ruling_payload.pop("attention", None)
        else:
            ruling_payload["attention"] = priority
        if args.dry_run:
            message = records.compose_message(ruling_payload)
            emit({"ruling": placeholder_id, "outcome": outcome, "bar_met": evaluation.bar_met,
                  "sent": "none", "level5_ingest": None, "dry_run": True, "message": message}, args)
            return 0
        compose = lambda rid: records.compose_message({**ruling_payload, "id": rid})
        delivery = None
        if outcome == "to-manager":
            delivery = {"target_address": "role:primary", "voice_label": run["desk_label"],
                        "message_builder": compose}
        elif outcome in ("settled", "going-ahead", "decided", "returned"):
            if addr.get("role"):
                if not _desk_accepts_role(item, addr):
                    raise ValueError("a role target stays with the Manager")
                target_address, route_kind, fallback_program = f"role:{addr['role']}", "standing_role", None
            else:
                target = str(addr.get("target") or "")
                if addr.get("sid") and not target.startswith(("socket:", "session:")):
                    target_address = f"session:{addr['sid']}"
                    fallback_program = addr.get("fallback_program") or target or None
                else:
                    target_address = target
                    fallback_program = addr.get("fallback_program")
                route_kind = "direct_steer"
            delivery = {"target_address": target_address, "route_kind": route_kind,
                        "fallback_program": fallback_program, "voice_label": run["desk_label"],
                        "message_builder": compose}
        docket, mail = _open_docket_and_mail(d)
        if delivery is not None and getattr(args, "when", None) is not None:
            delivery["when"] = args.when
        try:
            ruling_dict, message, created_new = d.commit_ruling(
                run["run_id"], draft["item"], ruling_payload, delivery=delivery, docket=docket, mail=mail)
        except OfferWithdrawn:
            print("REFUSED: offer withdrawn; this Desk run no longer owns its batch")
            return 1
        # commit_ruling already enqueued the one Mail row inside the same (desk, msg) transaction.
        sent = "pending" if message is not None else "none"
        l5 = None
        if created_new:
            try:
                l5 = ingest(cfg) if ingest is not None else ingest_level5(cfg, spawn=spawn)
            except Exception as error:
                # The ruling is already committed and delivered; a failed ingest handoff never fails it.
                l5 = {"started": None, "error": str(error)}
        emit({"ruling": ruling_dict["id"], "outcome": ruling_dict["outcome"],
              "bar_met": ruling_dict.get("bar_met"), "sent": sent, "level5_ingest": l5}, args)
        return 0


# @beacon[
#   id=opc-memory@desk_finish,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Finishes one Desk run in engine.desk inside the exact live gate: reads the run and its rulings from the database, refuses while any accepted item still lacks a ruling (exit 1), enrolls explain when a card or shown ruling matches desk_reports.for, and lets Desk.finish_run commit the run's transition and its one kind='ruling' card notice atomically inside the single (desk, msg) transaction, after failing closed on a Mail authority that is not live, before spawning detached explain --write-report unless the crunch file pauses automatic reports (the run stays enrolled and owed). An already-finished run is an idempotent retry: no gate, no run rewrite, and Mail.send's key returns the existing notice instead of a second row.,
# ]
def cmd_finish(args, cfg, *, caller_details=None, steer_fn=None, spawn=None, engine_store=None,
               seats=None, look_fn=None, standing_fn=None, desk=None):
    """Finish a run with its card notice, and hand the owed report to detached explain --write-report."""
    if desk is None and engine_store is not None:
        desk = Desk(engine_store)
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        if reason := caller_allowed(args.run, caller_details=caller_details):
            print("REFUSED: " + reason)
            return 1
        with d.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM desk_runs WHERE run_id=?", (args.run,))
            if not rows:
                raise ValueError(f"Desk run not found: {args.run}")
            run = dict(rows[0])
            items = snap.read("SELECT COUNT(*) FROM desk_run_items WHERE run_id=? AND accepted=1",
                              (run["run_id"],))[0][0]
        rulings = d.run_rulings(run["run_id"])
        cards = [r for r in rulings if r["outcome"] == "to-dan" and r["state"] == "active"]
        shown = [r for r in rulings if r.get("show_dan") is True and r["outcome"] not in records.CARDS
                 and r["state"] in ("active", "confirmed")]
        without_dan = sum(1 for r in rulings if r["outcome"] in records.WITHOUT_DAN and r["state"] != "wiped")
        selection = (cfg.get("desk_reports") or {}).get("for") or []
        enroll_explain = bool((cfg.get("desk_reports") or {}).get("dock")) and any(
            r["outcome"] in selection or ("show_dan" in selection and r.get("show_dan") is True)
            for r in rulings)
        run_view = {"run": run["run_id"], "desk": run["desk_label"], "batch": run["batch_id"]}
        card_notice_payload = None
        if cards or shown:
            card_notice_payload = {
                "target_address": "role:primary", "voice_label": run["desk_label"],
                "message_text": records.card_notice(run_view, cards, without_dan, shown)}
            if getattr(args, "when", None) is not None:
                card_notice_payload["when"] = args.when
        try:
            finished_run, notice = d.finish_run(run["run_id"], enroll_explain=enroll_explain,
                                                card_notice_payload=card_notice_payload)
        except OfferWithdrawn:
            print("REFUSED: offer withdrawn; this Desk run no longer owns its batch")
            return 1
        except ValueError as error:
            print("REFUSED: " + str(error))
            return 1
        # finish_run already enqueued the one Mail notice inside the same (desk, msg) transaction.
        notice_state = "pending" if notice is not None else None
        owed = bool(finished_run.get("explain_enrolled_at_ms")) and not finished_run.get("explain_done_at_ms")
        paused = owed and not claude_crunch.desk_reports_auto()
        if owed and not paused:
            try:
                import oc_usage_wake
                import service_env
                (spawn or oc_usage_wake._SPAWN)(
                    ["bash", str(REPO / "scripts/oc.sh"), "desk", "explain", "--write-report"],
                    env=service_env.child_environment()[0], cwd=str(REPO), unit_prefix="oc-desk-explain-",
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True, close_fds=True)
            except Exception as error:
                # A failed handoff leaves enrollment owed; it must never fail the notice.
                with contextlib.suppress(OSError):
                    _explain_log(cfg, f"{run['run_id']} · not started · {type(error).__name__}: "
                                      f"{_explain_error(error)}")
        if paused:
            # The run keeps its explain enrollment: the owed reports wait for the switch, none is dropped.
            _explain_log(cfg, f"{run['run_id']} · automatic report paused · {claude_crunch.SOURCE} "
                              "desk_reports_auto false · enrolled and owed")
        if getattr(args, "json", False):
            emit(finished_run, args)
        else:
            print(_finish_line(finished_run, items=items, cards=len(cards), shown=len(shown),
                               paused=paused, notice_state=notice_state))
        return 0


def _finish_line(run, *, items=0, cards=0, shown=0, paused=False, notice_state=None):
    parts = [
        f"{run['run_id']} finished",
        f"{items} {'item' if items == 1 else 'items'}",
        f"{cards} {'card' if cards == 1 else 'cards'}",
    ]
    if shown:
        parts.append(f"{shown} for Dan")
    if paused:
        parts.append("automatic report paused (enrolled and owed)")
    if notice_state:
        parts.append(f"notice {notice_state}")
    return " · ".join(parts)


# @beacon[
#   id=opc-memory@desk_wake,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Schedules one Desk wake entirely in the mailbox: parses --at as an ISO-8601 UTC instant, reads the body from --file (stdin for -), normalizes a bare [ap:…] target to its program address and enqueues one kind='wake' message with not_before so the worker delivers it then; writes no shell file, timer or second delivery store.,
# ]
def cmd_wake(args, cfg):
    """Enqueue one not-before Desk wake in the mailbox; never writes a shell file."""
    not_before = datetime.fromisoformat(args.at.replace("Z", "+00:00")).timestamp()
    body = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    recipient = f"program:{args.target}" if args.target.startswith("[ap:") else parse_recipient(args.target)
    program = args.target if args.target.startswith("[ap:") else None
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    opened = Store.open(cfg.get("engine_store_path"))
    try:
        Mail.ensure(opened)
        mail = Mail(opened, Seats(opened), desk_mirror=mirror_mail)
        mail.require_live()
        mail.send(key=f"desk:wake:{recipient}:{int(not_before)}:{digest}", kind="wake", when="now",
                  not_before=not_before, sender="desk", recipient=recipient, program=program, body=body,
                  authority="desk", sender_actor="desk", sender_class="standing_role",
                  author_kind="desk_ruling", wake_landed=False)
    finally:
        opened.close()
    return 0


# @beacon[
#   id=opc-memory@desk_cards,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Read-only desk cards on the live Desk database, entered only through the exact live protocol gate: --open reads the indexed active cards (waiting on Dan or passed to the Manager), without it reads every card in a non-wiped state; --json prints the ruling records and text prints the same cards.,
# ]
def cmd_cards(args, cfg, *, desk=None):
    with _open_live_desk(cfg, read_only=True, desk=desk) as d:
        cards = d.open_cards(include_all_cards=not args.open)
    if args.json:
        emit(cards, args)
    elif args.open:
        print("\n\n".join(records.card_text(r) for r in cards) or "No open cards.")
    else:
        print("\n\n".join(records.card_text(r) for r in cards) or "No cards.")
    return 0


def since_cutoff(since, *, everything=False):
    """--since as an epoch-millisecond cutoff: a duration such as 24h, 7d or 1w; with everything, 0 or all is None."""
    if everything and since in ("0", "all"):
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([hdw])", since)
    if not match:
        raise ValueError("--since must be a duration such as 24h, 7d or 1w" + (", or 0 for everything" if everything else ""))
    return time.time() * 1000 - float(match[1]) * {"h": 3600, "d": 86400, "w": 604800}[match[2]] * 1000


def written_ms(ruling):
    """When the Desk wrote the ruling, in epoch milliseconds; None when its record carries no readable time."""
    try:
        return records.millis(ruling["written"]["at"])
    except (KeyError, TypeError, ValueError):
        return None


# @beacon[
#   id=opc-memory@desk_settled,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Read-only desk settled [--since] straight from the live Desk database: rulings the Desk settled, went ahead or decided without Dan, excluding wiped ones, at or after the cutoff; text and --json carry the same records.,
# ]
def cmd_settled(args, cfg, *, desk=None):
    cutoff = int(since_cutoff(args.since))
    with _open_live_desk(cfg, read_only=True, desk=desk) as d:
        rulings = d.settled_since(cutoff)
    if args.json:
        emit(rulings, args)
    else:
        lines = []
        for r in rulings:
            words = "; ".join(f'{n.get("date_text")}: "{n["quote"]}"' for n in r["notes"] if n["basis"] == "quoted"
                              and n["load_bearing"]) or ("the Desk's own call, as the Manager: "
                                                         + " ".join(str(r.get("ruling") or "").split())[:240]
                                                         if r["outcome"] == "decided" else "no words of his cited")
            lines.append(f"{r['id']} · {r['item'].get('program')} · {r['question']} · {r['outcome']} · {words}\n"
                         f"overrule: oc.sh desk overrule {r['id']}")
        print("\n".join(lines) or "No proxy rulings in this window.")
    return 0


# @beacon[
#   id=opc-memory@desk_history,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Read-only history by window or exact id from the live Desk database, newest first; --json emits the Manager App's exact schemaVersion 1 envelope with unreadable always empty and enriches only mapping report fields on copies through the shared report view. No report-free ruling or text output changes and no ruling is written.,
# ]
def cmd_history(args, cfg, *, desk=None):
    ruling_id = getattr(args, "id", None)
    if ruling_id is not None:
        ruling_id = ruling_id.strip().upper()
    cutoff = None if ruling_id is not None else since_cutoff(args.since, everything=True)
    with _open_live_desk(cfg, read_only=True, desk=desk) as d:
        rulings = d.history(since_ms=None if cutoff is None else int(cutoff), ruling_id=ruling_id)
    rulings.sort(key=lambda r: (written_ms(r) or 0, str(r.get("id") or "")), reverse=True)
    if args.json:
        rulings = [{**r, "report": _report_view(cfg, r["report"])} if isinstance(r.get("report"), Mapping) else r
                   for r in rulings]
        emit({"schemaVersion": 1, "since": "one" if ruling_id is not None else args.since,
              **({"id": ruling_id} if ruling_id is not None else {}), "count": len(rulings), "rulings": rulings,
              "unreadable": []}, args)
        return 0
    lines = []
    for r in rulings:
        item = r.get("item") or {}
        lines.append(f"{r.get('id')} · {r.get('outcome')} · {r.get('state')} · {item.get('program') or 'none'} · "
                     f"{r.get('question') or r.get('title') or ''}")
        if r.get("outcome") != "returned" and r.get("state") not in ("overruled", "wiped"):
            lines.append(f"  overrule: oc.sh desk overrule {r.get('id')}")
    print("\n".join(lines) or "No Desk rulings in this window.")
    return 0


# @beacon[
#   id=opc-memory@report_view,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=The shared read-time report projection for history and explain: sidecar presence wins over stored errors then writing; reads lead JSON only and isolates directory sidecar and address failures without changing the ruling.,
# ]
def _report_view(cfg, report):
    """Read a report's sidecar, never its HTML; one failed check stays local to this report."""
    import oc_export
    import phone_links_server
    view = dict(report)
    view.pop("lead", None)
    folder, sidecar, landed = None, None, False
    try:
        stored = report.get("folder")
        if isinstance(stored, str) and stored and (Path(cfg["nexus_data"]) / stored).is_dir():
            folder = Path(cfg["nexus_data"]) / stored
        elif report.get("id"):
            folder = oc_export.artifact_dir(Path(cfg["nexus_data"]), report["id"])
    except Exception:
        folder = None
    if folder is not None:
        try:
            sidecar = folder / "lead.json"
            landed = sidecar.is_file()
        except Exception:
            landed = False
    error = report.get("error")
    view["state"] = "landed" if landed else "not started" if isinstance(error, str) and error else "writing"
    if landed:
        try:
            data = read_json(sidecar)
            if isinstance(data, dict) and isinstance(data.get("markdown"), str):
                view["lead"] = data["markdown"]
        except Exception:
            pass
    view["address"] = None
    if report.get("id") is not None:
        try:
            view["address"] = phone_links_server.address(report["id"])
        except Exception:
            pass
    return view


def explain_door(args: list[str], brief: str, fds=()) -> tuple[int, str, str]:
    result = subprocess.run(["bash", str(REPO / "scripts/oc.sh"), "html", "open", *args],
                            input=brief, capture_output=True, text=True, pass_fds=fds)
    return result.returncode, result.stdout, result.stderr


def explain_start(argv: list[str]) -> tuple[int, str, str]:
    result = subprocess.run(argv, capture_output=True, text=True)
    return result.returncode, result.stdout, result.stderr


def explain_dock_pages(dock: str) -> list[tuple[str, str]]:
    import oc_common
    import program_cards
    async def read():
        async with oc_common.WorkflowyHTTP() as wf:
            _, children = await program_cards._terrain(wf, dock)
        pages = []
        for child in children:
            title = child.get("name") or ""
            core = oc_common.ap_core(title)
            if core:
                pages.append((core, title))
        return pages
    return asyncio.run(read())


def explain_socket_sessions(socket: str) -> list[str]:
    """Read both backend owners without the optional seat listing's quiet fallback."""
    import oc_common
    import oc_claude
    import oc_backend
    core = oc_common.ap_core(socket) or socket
    rows = []
    for session in oc_common.oc_sessions():
        on = (session.get("metadata") or {}).get("socket") or ""
        if on and (oc_common.ap_core(on) or on) == core:
            rows.append(((session.get("time") or {}).get("created") or 0, session["id"]))
    try:
        claude = oc_claude.sessions_on_socket(socket)
    except oc_backend.SeatError as error:
        if error.exit_code != oc_backend.EXIT_NO_HOST or oc_backend.host_socket().exists():
            raise
        claude = []
    rows.extend((int(float(row.get("created") or 0) * 1000), row["id"]) for row in claude)
    rows.sort(key=lambda row: row[0], reverse=True)
    return [sid for _, sid in rows]


def explain_first_input(sid: str) -> dict:
    import oc_seat
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        return oc_seat.finish_first_input(sid, out=lambda *_: None)


def _explain_error(value):
    return next((line.strip() for line in str(value).splitlines() if line.strip()), "")


def _explain_log(cfg, line):
    folder = Path(cfg["state_dir"]) / "desk/explain"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "explain.log").open("a", encoding="utf-8") as stream:
        stream.write(records.iso() + " · " + line + "\n")


def _explain_line(result):
    report = result["report"] or {}
    tail = result["reason"] or f"[ap:{report.get('id')}] · writer {report.get('writer')}"
    return f"{result['id']} · {result['result']} · {tail}"


# @beacon[
#   id=opc-memory@ExplainCard,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Recover one Desk report under its existing card lock, refreshing the ruling live from the Desk database (never the archived Git file) and stamping automatic writers with kind desk_report and MGR_TOOL.desk_report; preserve readback-before-minting, exact first-input confirmation, report-only update_report persistence, background admission and failed-retry history.,
# ]
class _ExplainCard:
    """One locked visit; stamp automatic writers as background before the report-only locked field merge."""
    def __init__(self, cfg, rid, *, desk, ruling, legacy_path=None, again, door, start, dock_pages,
                 socket_sessions, first_input):
        self.cfg, self.rid, self.desk, self.ruling = cfg, rid, desk, ruling
        self.legacy_path, self.again = legacy_path, again
        self.door, self.start = door, start
        self.dock_pages, self.socket_sessions, self.first_input = dock_pages, socket_sessions, first_input
        self.last_report, self.report, self.new_writer = None, {}, False

    def result(self, outcome, reason):
        return {"id": self.rid, "result": outcome, "reason": reason, "report": deepcopy(self.last_report)}

    def persist(self, outcome):
        opened_ms = records.millis(self.report["opened_at"]) if self.report.get("opened_at") else None
        updated = self.desk.update_report(
            self.rid, report_id=self.report.get("id"), report_folder=self.report.get("folder"),
            report_opened_at_ms=opened_ms, report_writer=self.report.get("writer"),
            report_error=self.report.get("error"))
        self.last_report = deepcopy(updated.get("report"))

    def fail(self, reason):
        if self.again and not self.new_writer:
            return self.result("not started", "--again: " + reason)
        self.report["error"] = reason
        try:
            self.persist("not started")
        except Exception as error:
            return self.result("not started", f"{reason}; not recorded: {type(error).__name__}: {_explain_error(error)}")
        return self.result("not started", reason)

    def confirm(self, sid, reason):
        self.report["writer"] = sid
        try:
            answer = self.first_input(sid)
            state = str(answer.get("state") or "")
            accepted = state not in ("uncertain", "withheld") and bool(
                answer.get("sent") or state in ("delivered", "pending", "acknowledged", "accepted"))
            why = state or "no accepted receipt"
        except (Exception, SystemExit) as error:
            accepted, why = False, _explain_error(error) or type(error).__name__
        if not accepted:
            return self.fail(f"writer {sid}: first message not confirmed: {why}")
        self.report["error"] = None
        self.persist("started")
        return self.result("started", reason)

    def open(self, ruling, fd):
        title = " ".join(str(ruling.get("title") or ruling.get("question") or "").split())
        name = self.rid + (" · " + title if title else "")
        if len(name) > 60:
            name = name[:59] + "…"
        reach = ("a card for Dan: it asks him to decide" if ruling["outcome"] == "to-dan" else
                 "a pass-up to the Manager" if ruling["outcome"] == "to-manager" else
                 "decided by the Desk and marked for Dan's eyes" if ruling.get("show_dan") is True else
                 "asked for on demand")
        brief = (f"Desk card {self.rid}\nTitle: {title}\nProgram: {(ruling.get('item') or {}).get('program') or 'none'}\n"
                 f"How it reached Dan: {reach}\n"
                 f"Read the full ruling with: oc.sh desk history --id {self.rid} --json\n")
        if self.legacy_path:
            brief += f"Archived pre-DB file in nexus-data: {self.legacy_path}\n"
        brief += ("Write it by HTML REPORT [ap:JMH50D] section 11, A Desk card: the question, not the answer, "
                  "for someone who sees only the interface.\n")
        name_file = Path(self.cfg["state_dir"]) / "desk/explain" / (self.rid + ".name")
        dock = self.cfg["desk_reports"]["dock"]
        argv = ["--about", dock, "--under", dock, "--trigger", "desk", "--name-file", str(name_file),
                "--json", "--brief-file", "-"]
        if self.report["id"]:
            argv += ["--reuse", f"[ap:{self.report['id']}]"]
        name_file.write_text(name + "\n", encoding="utf-8")
        self.report["opened_at"] = records.iso()
        try:
            code, stdout, stderr = self.door(argv, brief, fds=(fd,))
        finally:
            name_file.unlink(missing_ok=True)
        from oc_common import ap_core
        from oc_receipt import read_receipt
        receipt = read_receipt(stdout)
        report = receipt.get("report") if isinstance(receipt, dict) and receipt.get("outcome") == "ok" else None
        raw_id = report.get("id") if isinstance(report, dict) else None
        ident = ap_core(raw_id) if isinstance(raw_id, str) else None
        folder = report.get("folder") if isinstance(report, dict) else None
        start_argv = report.get("start") if isinstance(report, dict) else None
        valid_start = isinstance(start_argv, list) and bool(start_argv) and all(isinstance(a, str) for a in start_argv)
        if code or not (ident and isinstance(folder, str) and folder.strip() and valid_start):
            reason = (_explain_error(stderr) or _explain_error(stdout) or
                      f"html open exited {code} with no output") if code else (
                          "html open printed no readable receipt: " + (_explain_error(stdout) or "nothing"))
            return None, reason
        self.report["id"] = ident.upper()
        directory = Path(folder.strip())
        try:
            directory = directory.relative_to(Path(self.cfg["nexus_data"]))
        except ValueError:
            pass
        self.report["folder"] = str(directory)
        return list(start_argv), None

    def visit(self, fd):
        try:
            ruling = self.desk.ruling_by_id(self.rid) or self.ruling
            self.ruling = ruling
            self.last_report = deepcopy(ruling.get("report"))
            old = self.last_report if isinstance(self.last_report, Mapping) else {}
            self.report = {key: old.get(key) for key in ("id", "folder", "opened_at", "writer", "error")}
            self.report["opened_at"] = self.report["opened_at"] or records.iso()
            state = _report_view(self.cfg, old)["state"]
            if not self.again and (state == "landed" or state == "writing" and old.get("writer")):
                return self.result("already", state)
            if not self.report["id"]:
                try:
                    pages = self.dock_pages(self.cfg["desk_reports"]["dock"])
                except Exception as error:
                    return self.fail("could not read the report Dock to look for an earlier page: " + _explain_error(error))
                matches = [core for core, title in pages if re.search(
                    r"HTML report · " + re.escape(self.rid) + r"(?= ·| #|$)", title)]
                if matches:
                    self.report["id"] = matches[0]
                    if len(matches) > 1:
                        _explain_log(self.cfg, f"{self.rid} · adopted [ap:{matches[0]}] · other pages: " +
                                     ", ".join(f"[ap:{core}]" for core in matches[1:]))
            if self.report["id"] and not self.again:
                sid = self.report["writer"]
                if not sid:
                    try:
                        sessions = self.socket_sessions(f"[ap:{self.report['id']}]")
                    except Exception as error:
                        return self.fail(f"could not tell whether a writer already started on [ap:{self.report['id']}]: "
                                         + _explain_error(error))
                    sid = sessions[0] if sessions else None
                if sid:
                    return self.confirm(sid, "found a writer started earlier")
            argv, error = self.open(ruling, fd)
            if error:
                return self.fail(error)
            prior = []
            socket = f"[ap:{self.report['id']}]"
            if self.again:
                try:
                    prior = self.socket_sessions(socket)
                except Exception as error:
                    return self.fail(f"could not tell whether a writer already started on {socket}: " + _explain_error(error))
            argv[argv.index("--agent") + 1] = self.cfg["desk_reports"]["writer"]
            # Desk reports start autonomously after a batch, unlike ordinary HTML writer jobs.
            if "--row" in argv:
                argv[argv.index("--row") + 1] = "MGR_TOOL.desk_report"
            else:
                argv += ["--row", "MGR_TOOL.desk_report"]
            if "--kind" in argv:
                argv[argv.index("--kind") + 1] = "desk_report"
            else:
                argv += ["--kind", "desk_report"]
            if "--json" not in argv:
                argv.append("--json")
            if "--no-map" not in argv:
                argv.append("--no-map")
            code, stdout, stderr = self.start(argv)
            from oc_receipt import read_receipt
            receipt = read_receipt(stdout)
            session = receipt.get("session") if isinstance(receipt, dict) else None
            sid = session if isinstance(session, str) and session and session not in prior else None
            if not sid:
                try:
                    sessions = [s for s in self.socket_sessions(socket) if s not in prior]
                except Exception as error:
                    return self.fail("the writer's start could not be confirmed: " + _explain_error(error))
                sid = sessions[0] if sessions else None
            if not sid:
                return self.fail(_explain_error(stderr) or _explain_error(stdout) or
                                 f"the writer start exited {code} with no session id and no output")
            self.new_writer = True
            return self.confirm(sid, None)
        except Exception as error:
            if not self.report:
                self.report = {"id": None, "folder": None, "opened_at": records.iso(), "writer": None, "error": None}
            return self.fail(f"{type(error).__name__}: {_explain_error(error)}")


# @beacon[
#   id=opc-memory@desk_explain,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Prints named rulings read-only unless --write-report: each id through the same authoritative Desk read as desk history --id, rendered whole by the shared ruling renderer, with no caller gate, report configuration, writer or state write (--again alone starts nothing). With --write-report it explains explicit ruling ids (Desk.ruling_by_id) or the enrolled owed backlog (the explain_pending index and Desk.run_rulings) through the existing report door and writer; serializes each card with an inherited door lock, reconciles pages and sessions, confirms first input, and persists report-only updates through Desk.update_report. While the crunch file pauses automatic reports (claude_crunch.desk_reports_auto) the bare backlog form waits and marks nothing done; named ids are asked for and go on.,
# ]
def cmd_explain(args, cfg, *, caller_details=None, door=None, start=None, dock_pages=None,
                socket_sessions=None, first_input=None, desk=None) -> int:
    """Print stored rulings, or explicitly write their HTML reports with --write-report."""
    ids = list(dict.fromkeys(rid.strip().upper() for rid in args.rulings))
    if not args.write_report:
        # Dan's lookup: the stored ruling printed whole through the same authoritative read `desk history --id`
        # makes and the one shared ruling renderer; no caller gate, report configuration, writer or state write.
        # `--again` is a writer option and starts nothing on its own.
        if not ids:
            print("Name ruling ids (DR-YYYYMMDD-NNN) to read them; --write-report starts their reports.")
            return 0
        with _open_live_desk(cfg, read_only=True, desk=desk) as d:
            found = []
            for rid in ids:
                rows = d.history(ruling_id=rid)
                found.append(rows[0] if rows else None)
        missing = [rid for rid, ruling in zip(ids, found) if ruling is None]
        rulings = [ruling for ruling in found if ruling is not None]
        if args.json:
            payload = {"schemaVersion": 1, "since": "one", "id": ids[0]} if len(ids) == 1 else {"schemaVersion": 1}
            payload.update(count=len(rulings), unreadable=[], rulings=[
                {**r, "report": _report_view(cfg, r["report"])} if isinstance(r.get("report"), Mapping) else r
                for r in rulings])
            emit(payload, args)
        else:
            lines = [records.render_ruling_record(ruling) for ruling in rulings]
            lines += [f"{rid} · no such ruling" for rid in missing]
            print("\n\n".join(lines))
        return 1 if missing else 0
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        if args.again and not ids:
            raise ValueError("--again requires explicit ruling ids")
        reason = caller_allowed(caller_details=caller_details)
        results = []
        refused = reason is not None
        if not reason and not ids and not claude_crunch.desk_reports_auto():
            # The bare backlog is the automatic path (a Desk finish's detached spawn): paused, it waits. Nothing is marked
            # done and no writer starts, so every enrolled run is still owed when the switch goes; named ids go on below.
            paused = (f"automatic Desk reports are paused ({claude_crunch.SOURCE}: desk_reports_auto false): the enrolled "
                      "runs stay owed until it is removed; name ruling ids (DR-YYYYMMDD-NNN) with --write-report "
                      "to write one now")
            _explain_log(cfg, paused)
            if args.json:
                emit({"schemaVersion": 1, "results": results, "reason": None, "paused": paused}, args)
            else:
                print(paused)
            return 0
        if not reason and not (cfg.get("desk_reports") or {}).get("dock"):
            reason = "desk_reports.dock is not set"
            results = [{"id": rid, "result": "not started", "reason": reason, "report": None} for rid in ids]
        if reason:
            _explain_log(cfg, ("REFUSED: " if refused else "not started · ") + reason)
        else:
            def legacy_git_path(rid):
                with d.store.read_snapshot() as snap:
                    rows = snap.read(
                        "SELECT b.legacy_git_path FROM desk_rulings r JOIN desk_ruling_bodies b"
                        " ON b.ruling_id = r.ruling_id WHERE r.ruling_id = ? AND r.legacy_imported = 1",
                        (rid,))
                return (rows[0][0] or None) if rows else None

            def one(rid, ruling, legacy=None):
                lock_path = Path(cfg["state_dir"]) / "desk/explain" / (rid + ".lock")
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                card = _ExplainCard(cfg, rid, desk=d, ruling=ruling, legacy_path=legacy, again=args.again,
                                    door=door or explain_door, start=start or explain_start,
                                    dock_pages=dock_pages or explain_dock_pages,
                                    socket_sessions=socket_sessions or explain_socket_sessions,
                                    first_input=first_input or explain_first_input)
                with lock_path.open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    return card.visit(lock.fileno())  # Close, never LOCK_UN: a door child may still own this lock.

            if ids:
                for rid in ids:
                    if not memory_ids.is_valid(rid, expected_kind="DR"):
                        row = {"id": rid, "result": "not started",
                               "reason": "not a ruling id (DR-YYYYMMDD-NNN)", "report": None}
                    else:
                        ruling = d.ruling_by_id(rid)
                        row = (one(rid, ruling, legacy_git_path(rid)) if ruling is not None else
                               {"id": rid, "result": "not started", "reason": "no such ruling", "report": None})
                    results.append(row)
            else:
                with d.store.read_snapshot() as snap:
                    pending = snap.read(
                        "SELECT run_id FROM desk_runs INDEXED BY desk_runs_explain_pending"
                        " WHERE explain_enrolled_at_ms IS NOT NULL AND explain_done_at_ms IS NULL"
                        " ORDER BY explain_enrolled_at_ms, run_id")
                selection = (cfg.get("desk_reports") or {}).get("for") or []
                for run_row in pending:
                    run_id = run_row[0]
                    rows = []
                    for ruling in d.run_rulings(run_id):
                        if (ruling["outcome"] in selection
                                or ("show_dan" in selection and ruling.get("show_dan") is True)):
                            rows.append(one(ruling["id"], ruling, legacy_git_path(ruling["id"])))
                    results.extend(rows)
                    if all(row["result"] in ("started", "already") for row in rows):
                        with d.store.write("desk") as tx:
                            tx.execute("UPDATE desk_runs SET explain_done_at_ms=COALESCE(explain_done_at_ms,?)"
                                       " WHERE run_id=?", (int(time.time() * 1000), run_id))
        for row in results:
            _explain_log(cfg, _explain_line(row))
        if args.json:
            emit({"schemaVersion": 1, "results": results, "reason": reason}, args)
        elif refused:
            print("REFUSED: " + reason)
        else:
            for row in results:
                print(_explain_line(row))
        return 1 if reason or any(row["result"] == "not started" for row in results) else 0


# @beacon[
#   id=opc-memory@desk_conversation,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Read-only `desk conversation`, any caller: Dan's recent conversation with the Manager as text (his words and the Manager's replies, never a tool call) within --chars across --sessions; with --program (repeatable) only the recent Manager turns naming each program's handle, --chars each, over --sessions conversations; --per-turn 0 keeps turns whole; --json gives the selection as rows. What the Desk's first message carries, on demand and wider.,
# ]
def cmd_conversation(args, cfg, *, select=None):
    programs = args.program or []
    overrides = {"per_turn": args.per_turn}
    if programs:
        overrides.update(program_chars=args.chars, program_sessions=args.sessions,
                         programs_chars=None if args.chars is None else args.chars * len(programs))
    else:
        overrides.update(recent_chars=args.chars, recent_sessions=args.sessions)
    selection = (select or manager_turns.select)(programs, include_recent=not programs, cfg=cfg, **overrides)
    if args.json:
        emit(manager_turns.as_json(selection), args)
    else:
        print(manager_turns.render(selection))
    return 0


# @beacon[
#   id=opc-memory@cmd_mode,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Shows or updates per-program Desk level bar and Grill Me mode in the live Desk database, entered only through the exact live protocol gate: --show reads every mode; a Manager or terminal caller updates one program (or default), merging partial flags against the current selection.,
# ]
def cmd_mode(args, cfg, *, caller_details=None, desk=None):
    with _open_live_desk(cfg, read_only=bool(args.show and not args.bar and not args.grill), desk=desk) as d:
        if args.show:
            modes = d.get_modes()
            print(json.dumps(modes, ensure_ascii=False) if args.json else formats.write_modes(modes), end="\n")
            return 0
        if reason := caller_allowed(caller_details=caller_details, categories=("manager", "terminal")):
            print("REFUSED: " + reason)
            return 1
        if not args.program or not (args.bar or args.grill):
            raise ValueError('mode requires a program and --bar or --grill; use --show to read')
        selected = records.mode_for(d.get_modes(), None if args.program == "default" else args.program)
        bar = parse_bar(args.bar) if args.bar else selected["bar"]
        grill = args.grill or selected["grill"]
        set_by = (caller_details or seats.caller_details)()["identity"].get("label") or "terminal"
        res = d.set_mode(args.program, bar=bar, grill_mode=grill, set_by=set_by)
        emit(res, args)
        return 0


# @beacon[
#   id=opc-memory@desk_fate,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Handles desk close, confirm, overrule and wipe: validates the DR id, then delegates the attested fate to Desk.record_fate, which writes the fate witness, advances the ruling's authority and supersedes the unsent deliveries it invalidates in one transaction; a Desk caller may not override a Manager, Dan or legacy fate (exit 1). W3-A P3 supplies the Docket and Mail so a direct fate mirrors into docket.on_desk_fate and withdraws its pending instruction inside the same transaction.,
# ]
def cmd_fate(args, cfg, *, caller_details=None, desk=None):
    """Change only this command's fate fields through the Desk's attested authority."""
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        if reason := caller_allowed(caller_details=caller_details):
            print("REFUSED: " + reason)
            return 1
        if not memory_ids.is_valid(args.ruling, expected_kind="DR"):
            raise ValueError("ruling not found: " + args.ruling)
        docket, mail = _open_docket_and_mail(d)
        try:
            updated = d.record_fate(args.ruling, args.command, note=args.note, by_turn=args.by_turn,
                                    caller_details=caller_details, docket=docket, mail=mail)
        except PermissionError as error:
            print("REFUSED: " + str(error))
            return 1
        emit({"ruling": updated["id"], "state": updated["state"], "fate": updated["fate"]}, args)
        return 0


def parse_bar(text):
    try:
        result = [int(n) for n in text.split(",")]
    except ValueError:
        raise ValueError("bar must name levels 1 through 6, comma separated") from None
    if not result or any(n not in range(1, 7) for n in result):
        raise ValueError("bar must name levels 1 through 6, comma separated")
    return result


def validate_round(round_):
    if not isinstance(round_, dict):
        raise ValueError("a Grill Me round must be a YAML mapping")
    missing = [key for key in ("round", "bar", "program", "context", "questions") if key not in round_]
    if missing:
        raise ValueError("missing round fields: " + ", ".join(missing))
    if not isinstance(round_["questions"], list):
        raise ValueError("round questions must be a list")
    for question in round_["questions"]:
        if not isinstance(question, dict) or any(key not in question for key in ("n", "q", "recommended")):
            raise ValueError("each round question requires n, q and recommended")
    return round_


# @beacon[
#   id=opc-memory@desk_proxy_context,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Builds Grill Me proxy opening context from horizon.md, last-24h L1 turns (index + live), and the program CARD.md selected by the root manifest's unit entry (card_path), with no git ls-files or path scan.,
# ]
def proxy_context(cfg, db, round_, *, live_turns=None, now_ms=None):
    """Horizon, recent chat words and a committed card, with explicit omissions."""
    now_ms = now_ms or int(time.time() * 1000)
    horizon = Path(cfg["nexus_data"]) / "memory/horizon.md"
    lines = ["# Orientation only, never evidence",
             horizon.read_text(encoding="utf-8") if horizon.exists() else "Horizon is not present yet; omitted.",
             "# Dan's own turns from the last 24 hours (newest first)"]
    cutoff = now_ms - 86400000
    words = [dict(row) for row in db.execute(store.JOINED + """
        WHERE d.level=1 AND d.event_ts>=? AND c.class IN ('said','relayed')
        ORDER BY d.event_ts DESC,c.seq""", (cutoff,))]
    from memory import l1_history
    live = (live_turns or l1_history.live_turns)(db, hours=24)
    for doc in live:
        if doc["event_ts"] >= cutoff:
            for pos, chunk in enumerate(doc["chunks"]):
                if chunk["class"] in ("said", "relayed"):
                    words.append({**doc, **chunk, "doc_key": doc["key"], "seq": chunk.get("seq", pos)})
    seen, recent, size = set(), [], 0
    for row in sorted(words, key=lambda r: (-r["event_ts"], r["seq"])):
        ref = row["doc_key"] + "¶" + str(row["seq"])
        if ref in seen:
            continue
        seen.add(ref)
        block = (f"[L1·{row['class']}] {records.date_text(row['event_ts'], row.get('session'), ref)} · ref {ref}\n"
                 + row["text"] + "\n")
        if size + len(block) > 40000:
            remaining = 40000 - size
            if remaining > 0:
                recent.append(block[:remaining])
            break
        recent.append(block)
        size += len(block)
    lines += recent or ["No indexed or live words in this window."]
    if not (getattr(db, "live_info", {}) or {}).get("on", False) and live_turns is None:
        lines.append("Live read: " + str(getattr(db, "live_info", {}).get("reason") or "off"))
    program = round_.get("program")
    core = str(program or "").removeprefix("[ap:").removesuffix("]")
    import oc_export_manifest as export_manifest
    card_path = None
    if core:
        index = export_manifest.load_index_manifest(cfg["nexus_data"])
        card_path = (index.get("units") or {}).get(core, {}).get("card_path")
    lines += ["# Program card", git(cfg["nexus_data"], "show", "HEAD:" + card_path) if card_path
              else "Program CARD.md is not present at HEAD; omitted."]
    lines += ["# Round 1", "Use this round's explicit bar in searches (--bar " +
              ",".join(map(str, round_["bar"])) + ").", formats._dump(round_)]
    return "\n\n".join(lines)


def proxy_answers(reply, round_, db, *, fresh_days=30, now_ms=None):
    """Parse proxy answers through memory.formats.parse_proxy_answers; print only the verified view (§2.8)."""
    data = formats.parse_proxy_answers(reply)
    answers = {str(a["n"]): a for a in data["answers"] if isinstance(a, dict) and "n" in a}
    view, verified = [], []
    for question in round_["questions"]:
        n = question["n"]
        answer = answers.get(str(n), {"n": n, "status": "none", "leads": []})
        evidence = None
        if answer.get("status") == "answered" and answer.get("ref") and answer.get("quote"):
            evidence = records.resolve_quote(answer, db, round_["bar"],
                now_ms=now_ms or int(time.time() * 1000), fresh_days=fresh_days)
        if evidence and not evidence.get("error") and evidence["at_bar"] and evidence["current"]:
            level = evidence["effective_level"]
            cls = "said" if level == 1 else evidence["class"]
            view += [f"{n} · AT THE BAR · L{level}·{cls} · {evidence['date_text']} · quote verified · "
                     f"{answer.get('answer', '')}",
                     f'   "{answer["quote"]}"   ref {evidence["citation"]}']
            verified.append({**answer, "verified": True, "effective_level": level,
                             "ref": evidence["citation"]})
        elif answer.get("status") == "answered":
            why = (evidence or {}).get("error") or (
                "the evidence is stale" if evidence and not evidence["current"] else
                "the quotation is below the bar" if evidence else "the quotation or ref is missing")
            lead = (evidence or {}).get("lead")
            view.append(f"{n} · NOT AT THE BAR · {why}" + (f" (nearest lead: {lead})" if lead else "")
                        + " · treat as unanswered")
            verified.append({**answer, "verified": False, "why": why})
        else:
            leads = ", ".join(str(lead) for lead in answer.get("leads", [])) or "none"
            line = f"{n} · NO ANSWER AT THE BAR · leads: {leads}"
            if answer.get("needs_fact"):
                line += " · needs fact: " + answer["needs_fact"]
            view.append(line)
            verified.append({**answer, "verified": False})
    return "\n".join(view), verified


def _proxy_backend(proxy_session: str, agent: str | None = None) -> str:
    """The native backend a proxy session id names; the id wins over the configured agent's route."""
    if proxy_session.startswith("cc-"):
        return "claude"
    if proxy_session.startswith("ses_"):
        return "opencode"
    if agent:
        import oc_backend
        return oc_backend.backend_for(agent)
    return "claude"


def _extract_oc_message_text(item) -> str | None:
    """The exact text an OpenCode message item carries, from ``text``, its payload, or its text parts."""
    if not isinstance(item, Mapping):
        return None
    text = item.get("text")
    if isinstance(text, str):
        return text
    payload = item.get("payload")
    if isinstance(payload, Mapping) and isinstance(payload.get("text"), str):
        return payload["text"]
    parts = item.get("parts")
    if isinstance(parts, (list, tuple)):
        texts = [part.get("text") for part in parts
                 if isinstance(part, Mapping) and part.get("type") == "text" and isinstance(part.get("text"), str)]
        if texts:
            return "".join(texts)
    return None


# @beacon[
#   id=opc-memory@desk_proxy_first_input,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Classifies whether a proxy session holds exactly its recorded first input: an OpenCode session is read before its exact msg_ id in inbox or paged history with the unchanged body, a Claude execution by its state and per-UUID receipt, and session existence alone never returns input_received; session_absent, session_exists_input_missing, session_gone_unasked, input_conflict, receipt_uncertain and host_unreadable stay distinct so no caller resends what it cannot prove was not admitted.,
# ]
def proxy_first_input_state(backend: str, eid: str, mid: str, expected_text: str) -> tuple[str, str | None]:
    """Classify whether the proxy session holds exactly its recorded first input.

    Session existence alone never answers ``input_received``: the native owner's exact id and unchanged body
    are required, and every unreadable or unsure answer is returned as its own retryable kind so no caller can
    resend a message it cannot prove was not admitted."""
    if backend == "opencode":
        import oc_client
        try:
            oc_client.oc_get(f"/api/session/{eid}")
        except oc_client.OpenCodeError as error:
            if error.status == 404:
                return "session_absent", None
            return "host_unreadable", str(error)
        except Exception as error:  # a transport failure is not absence
            return "host_unreadable", f"{type(error).__name__}: {error}"
        try:
            state, item = oc_client.prompt_evidence(eid, mid)
        except Exception as error:
            return "receipt_uncertain", str(error)
        if state in ("delivered", "pending") and isinstance(item, Mapping) and item.get("id") == mid:
            if _extract_oc_message_text(item) == expected_text:
                return "input_received", state
            return "input_conflict", "admitted prompt text mismatch"
        if state == "missing":
            try:
                inbox = oc_client.oc_inbox(eid)
                recent = oc_client.oc_recent_messages(eid, 1)
            except Exception as error:
                return "receipt_uncertain", str(error)
            if not inbox and not recent:
                return "session_exists_input_missing", None
            return "input_conflict", "another input already exists on proxy session"
        return "receipt_uncertain", str(state)
    import oc_claude
    try:
        host = oc_claude.connect()
    except Exception as error:
        return "host_unreadable", str(error)
    try:
        status = host.call("state", execution_id=eid, wait=True)
    except Exception as error:
        if getattr(error, "code", None) == "EXECUTION_NOT_FOUND" or "EXECUTION_NOT_FOUND" in str(error):
            return "session_absent", None
        return "host_unreadable", str(error)
    try:
        receipt = host.call("receipt", execution_id=eid, message_uuid=mid, wait=True)
    except Exception as error:
        return "receipt_uncertain", str(error)
    if receipt is not None:
        status_text = receipt.get("status")
        if status_text in ("uncertain", "withheld"):
            return "receipt_uncertain", str(status_text)
        if receipt.get("acknowledged") or receipt.get("completed") or status_text == "accepted":
            if receipt.get("message_uuid") != mid:
                return "input_conflict", "Claude receipt message_uuid mismatch"
            if receipt.get("text") is not None and receipt.get("text") != expected_text:
                return "input_conflict", "Claude receipt text mismatch"
            expected_sha = hashlib.sha256(expected_text.encode("utf-8")).hexdigest()
            if receipt.get("body_sha256") is not None and receipt.get("body_sha256") != expected_sha:
                return "input_conflict", "Claude receipt body_sha256 mismatch"
            return "input_received", ("acknowledged"
                                      if (receipt.get("acknowledged") or receipt.get("completed")) else "accepted")
        return "receipt_uncertain", str(status_text)
    if status.get("last_input_uuid") or (status.get("pending_message_uuids") or []):
        return "input_conflict", "another input present on Claude proxy"
    if status.get("owner") == "gone":
        return "session_gone_unasked", None
    return "session_exists_input_missing", None


def _proxy_round_from_rows(path, rows, desk) -> dict:
    """Rebuild the round in hand from its typed rows, with the display YAML's own fields when it still exists."""
    round_num = int(rows[0]["round_num"])
    round_ = {"round": round_num,
              "questions": [{"n": int(row["question_num"]), "q": row["question_text"],
                             "item_ref": row["item_ref"], "ruling_id": row["ruling_id"]} for row in rows]}
    scratch = Path(path) / "rounds" / f"round-{round_num}.yaml"
    if scratch.exists():
        stored = formats._load(scratch.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            round_ = {**stored, **round_}
    round_.setdefault("bar", list(desk.get_modes()["default"]["bar"]))
    return round_


def _wait_for_proxy_mail(store, mail_key: str, *, deadline: float,
                         poll_s: float = 0.5) -> tuple[str, str | None, str | None]:
    """Wait for one follow-up round's steer message to reach a delivery that names its native input.

    ``("delivered", native_message_id, None)`` once a settled row carries the native identity (or one of its
    admitted or resolved attempts does); ``("timeout", None, detail)`` while the row is still pending or
    delivering at the deadline, with zero sleep when the deadline has already passed; ``("failed", None, detail)``
    for a missing row, a delivery without a native identity, or any state that can never complete."""
    while True:
        with store.read_snapshot() as snap:
            rows = snap.read("SELECT id, state, native_message_id, consumed_state, why FROM msg_messages"
                             " WHERE key=?", (mail_key,))
        if not rows:
            return "failed", None, f"mail message {mail_key!r} is missing from msg_messages"
        row = dict(rows[0])
        if row["state"] == "delivered" or row["consumed_state"] == "consumed":
            native_mid = row["native_message_id"]
            if not native_mid:
                with store.read_snapshot() as snap:
                    attempts = snap.read(
                        "SELECT native_message_id FROM msg_attempts WHERE message=?"
                        " AND state IN ('admitted', 'resolved') ORDER BY n DESC LIMIT 1", (row["id"],))
                if attempts:
                    native_mid = attempts[0]["native_message_id"]
            if not native_mid:
                return "failed", None, f"mail {mail_key!r} is delivered without a native_message_id"
            return "delivered", str(native_mid), None
        if row["state"] in ("pending", "delivering"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout", None, f"mail {mail_key!r} is still {row['state']}"
            time.sleep(min(poll_s, remaining))
            continue
        return "failed", None, (f"mail {mail_key!r} cannot be delivered (state={row['state']!r}"
                                + (f": {row['why']}" if row["why"] else "") + ")")


def _wait_for_proxy_turn_input(session: str, native_mid: str, *, deadline: float,
                               result_text: list[str], poll_s: float = 0.5) -> int:
    """Wait for the turn answering ``native_mid`` and append only that turn's assistant reply text.

    A later round never collects the previous round's words: OpenCode completion requires the closing idle
    witness after the delivered input and before any later user input, not a cached card or an empty active map.
    Claude and Antigravity use their exact input receipts. Returns 0 with the final non-empty reply appended,
    2 at the deadline, 4 on attention, and raises ``oc_claude.SeatError`` when the session is gone."""
    import oc_backend
    import oc_claude
    if oc_backend.is_agy_handle(session):
        import oc_agy
        remaining = max(0.0, deadline - time.monotonic())
        with contextlib.redirect_stdout(io.StringIO()):
            return oc_agy.wait_turn(session, max_s=remaining, result_text=result_text,
                                    message_uuid=native_mid)
    if oc_backend.is_claude_handle(session):
        host = oc_claude.connect(require_seats=False, wait=False)
        while True:
            receipt = host.call("receipt", execution_id=session, message_uuid=native_mid, wait=False)
            turn = oc_claude._input_turn(receipt) if receipt is not None else None
            if turn is not None:
                if turn.phase == "attention":
                    return oc_backend.EXIT_ATTENTION
                if turn.phase == "done":
                    final = str((turn.evidence.get("result") or {}).get("result") or "").strip()
                    result_text.append(final)
                    return 0
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return 2
            time.sleep(min(poll_s, remaining))
    import oc_client
    import seat_turn
    from engine.meta.opencode import outcome
    while True:
        msgs = oc_client.oc_messages(session)
        idx = next((i for i, message in enumerate(msgs)
                    if isinstance(message, Mapping) and message.get("id") == native_mid), None)
        idle_msg = None
        if idx is not None:
            turn_asst = []
            for idle_pos, message in enumerate(msgs[idx + 1:], start=idx + 1):
                kind = oc_client.msg_type(message)
                if kind == "user":
                    break
                if kind == "assistant":
                    turn_asst.append(message)
                if kind == "idle":
                    idle_msg = message
                    break
            if idle_msg is not None:
                ended, _error = outcome(msgs[:idle_pos + 1])
                if ended in ("failed", "interrupted"):
                    return oc_backend.EXIT_ATTENTION
                if ended == "succeeded":
                    for message in reversed(turn_asst):
                        final = (oc_client.msg_text(message)
                                 or _extract_oc_message_text(message) or "").strip()
                        if final:
                            result_text.append(final)
                            return 0
                    return oc_backend.EXIT_ATTENTION
        if idle_msg is None:
            try:
                turn = seat_turn.turn_end(session)
            except Exception:  # an unreadable card is unknown, never done
                turn = None
            phase = getattr(turn, "phase", "unknown") if turn is not None else "unknown"
            if phase == "gone":
                raise oc_claude.SeatError(f"proxy session {session} is gone")
            if phase == "attention" and (turn.evidence or {}).get("input_id") == native_mid:
                return oc_backend.EXIT_ATTENTION
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 2
        time.sleep(min(poll_s, remaining))


# @beacon[
#   id=opc-memory@desk_ask_proxy,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Start or collect the run's Grill Me proxy from the typed desk_proxy_rounds and desk_proxy_answers rows through the existing memory launcher and backend-neutral wait owner: an exclusive claim commits the durable prompt text and the pre-minted native input identity before any host contact, a first round becomes dispatched only on a verified exact first-input receipt (a create-to-send kill is finished by oc_seat.finish_first_input and re-verified, an uncertain or unreadable receipt never resends), a collect on an already dispatched first round skips the claim and the launch and collects, a later round commits its rows and its one steer message in the same desk+msg transaction and its collect waits for that message's delivery and native input completion (OpenCode's own closing idle witness) so only that round's final non-empty reply is recorded, and collect records the answers idempotently with zero writes on a repeat while every round scratch file stays display only.,
# ]
def cmd_ask_proxy(args, cfg, *, caller_details=None, start_seat=None, follow_up=None, wait=None,
                  db=None, live_turns=None, desk=None):
    from engine.desk.store import DeskProxyInFlight
    from proc_witness import proc_witness
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        if reason := caller_allowed(args.run, caller_details=caller_details):
            print("REFUSED: " + reason)
            return 1
        with d.store.read_snapshot() as snap:
            found = snap.read("SELECT * FROM desk_runs WHERE run_id=?", (args.run,))
            if not found:
                raise ValueError(f"Desk run not found: {args.run}")
            run = dict(found[0])
        run_id = run["run_id"]
        path = run_dir(cfg, run_id)
        (path / "rounds").mkdir(parents=True, exist_ok=True)
        (path / "proxy").mkdir(parents=True, exist_ok=True)
        proxy_cfg = cfg["seats"]["proxy"]
        agent = proxy_cfg.get("agent")
        claimant = proc_witness(os.getpid())

        def rounds_of(number):
            with d.store.read_snapshot() as snap:
                return [dict(r) for r in snap.read(
                    "SELECT * FROM desk_proxy_rounds WHERE run_id=? AND round_num=? ORDER BY question_num",
                    (run_id, number))]

        def collect_hint():
            print(f"oc.sh desk ask-proxy --run {run_id} --collect")

        def expected_for(session, body):
            return f"You are the proxy (session {session}).\n\n" + (body or "")

        def launch(session, message, body):
            """Start the proxy seat once through the existing memory launcher, on the claimed identity."""
            with contextlib.redirect_stdout(io.StringIO()):
                return (start_seat or seats.start_seat)(
                    "proxy", path / "proxy", body, **proxy_cfg,
                    extra_labels={"run": run_id, "desk": run["desk_label"]},
                    new_execution_id=lambda _sid=session: _sid, message_uuid=message)

        def dispatch(session, message, receipt):
            return d.mark_proxy_dispatched(run_id, round_num, proxy_session=session,
                                           round_input_uuid=message, input_receipt_state=receipt)

        if args.collect:
            with d.store.read_snapshot() as snap:
                latest = snap.read("SELECT MAX(round_num) AS n FROM desk_proxy_rounds WHERE run_id=?",
                                   (run_id,))[0]["n"]
            if latest is None:
                raise ValueError("no proxy round to collect")
            round_num = int(latest)
            rows = rounds_of(round_num)
            round_ = _proxy_round_from_rows(path, rows, d)
            if (int(run["proxy_round_completed"] or 0) >= round_num
                    and all(row["state"] == "answered" for row in rows)):
                committed = [row["answer"] for row in d.proxy_rounds(run_id)
                             if row["round_num"] == round_num and row["answer"] is not None]
                if args.json:
                    emit({"round": round_num, "answers": committed, "view": ""}, args)
                else:
                    print(f"Round {round_num} is already answered; nothing collected.")
                return 0
        else:
            round_ = validate_round(formats._load(Path(args.round_file).read_text(encoding="utf-8")))
            round_num = int(round_["round"])
            (path / "rounds" / f"round-{round_num}.yaml").write_text(formats._dump(round_), encoding="utf-8")
            rows = rounds_of(round_num)
        index = db if db is not None else store.open_reader(cfg)
        try:
            import oc_claude
            try:
                session = run.get("proxy_session")
                if round_num == 1:
                    if not args.collect:
                        if rows:
                            session, round_input = rows[0]["proxy_session"], rows[0]["round_input_uuid"]
                            prompt_body = rows[0]["first_prompt_text"]
                        else:
                            prompt_body = proxy_context(cfg, index, round_, live_turns=live_turns)
                            session, round_input = seats.new_input_ids(agent)
                        claimed = d.claim_proxy_round(
                            run_id, 1, round_["questions"], proxy_session=session,
                            round_input_uuid=round_input, claimant=claimant, first_prompt_text=prompt_body)
                    else:
                        if not rows:
                            raise ValueError("no proxy round to collect")
                        if all(row["state"] == "dispatched" for row in rows):
                            session, round_input = rows[0]["proxy_session"], rows[0]["round_input_uuid"]
                            prompt_body = rows[0]["first_prompt_text"]
                            claimed = None
                        else:
                            claimed = d.claim_proxy_round(
                                run_id, 1, round_["questions"], proxy_session=rows[0]["proxy_session"],
                                round_input_uuid=rows[0]["round_input_uuid"], claimant=claimant,
                                first_prompt_text=rows[0]["first_prompt_text"])
                    if claimed is not None:
                        session, round_input = claimed["proxy_session"], claimed["round_input_uuid"]
                        prompt_body = claimed["first_prompt_text"]
                    backend = _proxy_backend(session, agent)
                    expected = expected_for(session, prompt_body)
                    if (claimed is not None and not args.collect
                            and not claimed["reclaimed"] and not claimed["rotated"]):
                        launch(session, round_input, prompt_body)
                        kind, detail = proxy_first_input_state(backend, session, round_input, expected)
                        if kind == "input_received":
                            dispatch(session, round_input, detail)
                        elif kind == "input_conflict":
                            print("Proxy first input conflict: " + str(detail))
                            return 3
                        else:
                            print(f"Proxy first input is {kind}: {detail}")
                            collect_hint()
                            return 2
                    elif claimed is not None:
                        kind, detail = proxy_first_input_state(backend, session, round_input, expected)
                        if kind == "input_received":
                            dispatch(session, round_input, detail)
                        elif kind == "session_exists_input_missing":
                            import oc_seat
                            try:
                                with contextlib.redirect_stdout(io.StringIO()):
                                    ans = oc_seat.finish_first_input(session)
                            except (SystemExit, Exception) as error:
                                print("Proxy first input could not be finished: " + str(error))
                                collect_hint()
                                return 2
                            if not (isinstance(ans, Mapping) and ans.get("session") == session
                                    and ans.get("message_id") == round_input
                                    and ans.get("state") in ("delivered", "pending", "acknowledged", "accepted")):
                                print("Proxy first input recovery returned an unverified receipt: " + str(ans))
                                collect_hint()
                                return 2
                            kind, detail = proxy_first_input_state(backend, session, round_input, expected)
                            if kind == "input_conflict":
                                print("Proxy first input conflict: " + str(detail))
                                return 3
                            if kind != "input_received":
                                print(f"Proxy first input is {kind}: {detail}")
                                collect_hint()
                                return 2
                            dispatch(session, round_input, ans["state"])
                        elif kind == "session_absent":
                            launch(session, round_input, prompt_body)
                            kind, detail = proxy_first_input_state(backend, session, round_input, expected)
                            if kind != "input_received":
                                print(f"Proxy first input is {kind}: {detail}")
                                collect_hint()
                                return 2
                            dispatch(session, round_input, detail)
                        elif kind == "session_gone_unasked":
                            session, round_input = seats.new_input_ids(agent)
                            claimed = d.claim_proxy_round(
                                run_id, 1, round_["questions"], proxy_session=session,
                                round_input_uuid=round_input, claimant=claimant,
                                first_prompt_text=prompt_body, replace_gone_session=run.get("proxy_session"))
                            session, round_input = claimed["proxy_session"], claimed["round_input_uuid"]
                            expected = expected_for(session, prompt_body)
                            launch(session, round_input, prompt_body)
                            kind, detail = proxy_first_input_state(backend, session, round_input, expected)
                            if kind != "input_received":
                                print(f"Proxy first input is {kind}: {detail}")
                                collect_hint()
                                return 2
                            dispatch(session, round_input, detail)
                        elif kind == "input_conflict":
                            print("Proxy first input conflict: " + str(detail))
                            return 3
                        else:
                            print(f"Proxy first input is {kind}: {detail}")
                            collect_hint()
                            return 2
                else:
                    if not session:
                        raise ValueError("no proxy session to follow up")
                    if not args.collect:
                        round_input = seats.new_input_ids(agent)[1]
                        if follow_up is None:
                            claimed = d.claim_proxy_round(
                                run_id, round_num, round_["questions"], proxy_session=session,
                                round_input_uuid=round_input, claimant=claimant,
                                mail_body=formats._dump(round_))
                        else:
                            claimed = d.claim_proxy_round(
                                run_id, round_num, round_["questions"], proxy_session=session,
                                round_input_uuid=round_input, claimant=claimant)
                            follow_up(session, formats._dump(round_))
                            d.mark_proxy_dispatched(run_id, round_num, proxy_session=session,
                                                    round_input_uuid=round_input,
                                                    input_receipt_state="accepted")
                        session = claimed["proxy_session"]
                with d.store.read_snapshot() as snap:
                    round_rows = [dict(row) for row in snap.read(
                        "SELECT state, mail_key, proxy_session FROM desk_proxy_rounds"
                        " WHERE run_id=? AND round_num=?", (run_id, round_num))]
                states = [row["state"] for row in round_rows]
                if not states or any(state != "dispatched" for state in states):
                    print(f"Proxy round {round_num} is {', '.join(sorted(set(states))) or 'absent'}: not dispatched")
                    collect_hint()
                    return 2
                mail_key = next((row["mail_key"] for row in round_rows if row["mail_key"]), None)
                session = session or round_rows[0]["proxy_session"]
                deadline = time.monotonic() + max(0.0, float(args.max or 0))
                buf = []
                if round_num > 1 and mail_key:
                    mail_state, native_mid, mail_detail = _wait_for_proxy_mail(
                        d.store, mail_key, deadline=deadline)
                    if mail_state == "timeout":
                        print(f"Proxy follow-up {mail_detail}.")
                        collect_hint()
                        return 2
                    if mail_state != "delivered":
                        print(f"Proxy follow-up delivery failed: {mail_detail}")
                        return 3
                    if wait:
                        import inspect
                        remaining = max(0, int(math.ceil(deadline - time.monotonic())))
                        parameters = inspect.signature(wait).parameters
                        if "message_uuid" in parameters or any(
                                parameter.kind is inspect.Parameter.VAR_KEYWORD
                                for parameter in parameters.values()):
                            rc = wait(session, max_s=remaining, result_text=buf, out=lambda *_: None,
                                      message_uuid=native_mid)
                        else:
                            rc = wait(session, max_s=remaining, result_text=buf, out=lambda *_: None)
                    else:
                        rc = _wait_for_proxy_turn_input(session, native_mid, deadline=deadline,
                                                        result_text=buf)
                elif wait:
                    rc = wait(session, max_s=args.max, result_text=buf, out=lambda *_: None)
                else:
                    import oc_seat
                    with contextlib.redirect_stdout(io.StringIO()):
                        rc = oc_seat.wait_any(session, max_s=args.max, result_text=buf)
            except DeskProxyInFlight as error:
                print(str(error))
                collect_hint()
                return 2
            except oc_claude.SeatError as error:
                d.update_run_state(run_id, "failed", why=str(error))
                print("Proxy could not start or continue: " + str(error))
                return 3
            if rc:
                print(f"Proxy wait returned {rc}.")
                if rc == 2:
                    collect_hint()
                    return 2
                return 1
            view, answers = proxy_answers("\n\n".join(buf), round_, index, fresh_days=cfg.get("fresh_days", 30))
            base = path / "rounds" / f"round-{round_num}"
            base.with_suffix(".answers.txt").write_text(view + "\n", encoding="utf-8")
            d.record_proxy_answers(run_id, round_num, answers)
            if args.json:
                emit({"round": round_num, "answers": answers, "view": view}, args)
            else:
                print(view)
            return 0
        finally:
            if db is None:
                index.close()


def cmd_import_legacy(args, cfg, *, caller_details=None):
    """The historical D-4 importer is retired after W2-C: nothing is imported and no migrate module is loaded."""
    refused = caller_allowed(caller_details=caller_details, categories=("manager", "terminal"))
    if refused:
        print("REFUSED: " + refused, file=sys.stderr)
        return 1
    raise ValueError("desk migrate is retired after W2-C")


def cmd_sweep(args, cfg):
    """Additive recovery scheduler, fenced by the exact protocol until D-4."""
    from dataclasses import asdict
    from engine.desk import Desk, sweep
    with Desk.open() as desk:
        result = sweep(desk.store, cfg)
    emit(asdict(result), args)
    return 0


def build_parser():
    from oc_common import prose_flag
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    source = run.add_mutually_exclusive_group(required=True)
    source.add_argument("--batch-file")
    source.add_argument("--batch")
    source.add_argument("--item-file", help="one hand-authored item: a UTF-8 file, or - for stdin")
    run.add_argument("--program")
    run.add_argument("--from", dest="from_")
    run.add_argument("--offer-token", default=None)
    run.add_argument("--offer-role", default=None)
    run.add_argument("--offer-batch", default=None)
    run.add_argument("--dry-run", action="store_true")
    status = commands.add_parser("status")
    status.add_argument("--run")
    status.add_argument("--legacy-open", action="store_true",
                        help="list imported deliveries that still need an explicit resolution")
    rule = commands.add_parser("rule")
    rule.add_argument("--run", required=True)
    rule.add_argument("--file", required=True)
    rule.add_argument("--when", choices=("now", "idle"), default=None)
    rule.add_argument("--dry-run", action="store_true")
    proxy = commands.add_parser("ask-proxy")
    proxy.add_argument("--run", required=True)
    round_source = proxy.add_mutually_exclusive_group(required=True)
    round_source.add_argument("--round-file")
    round_source.add_argument("--collect", action="store_true")
    proxy.add_argument("--max", type=float, default=540)
    finish = commands.add_parser("finish")
    finish.add_argument("--run", required=True)
    finish.add_argument("--when", choices=("now", "idle"), default=None)
    cards = commands.add_parser("cards")
    cards.add_argument("--open", action="store_true")
    settled = commands.add_parser("settled")
    settled.add_argument("--since", default="24h")
    history = commands.add_parser("history")
    history_source = history.add_mutually_exclusive_group()
    history_source.add_argument("--since", default="24h", help="a duration such as 1h, 24h or 7d; 0 for every ruling")
    history_source.add_argument("--id", help="read only this DR-YYYYMMDD-NNN ruling")
    explain = commands.add_parser("explain")
    explain.add_argument("rulings", nargs="*")
    explain.add_argument("--again", action="store_true")
    explain.add_argument("--write-report", action="store_true",
                         help="start the HTML report writer; without it explain only prints the stored ruling")
    talk = commands.add_parser("conversation", help="Dan's recent conversation with the Manager, text only")
    talk.add_argument("--program", action="append", help="only the recent Manager turns naming this program "
                                                         "(repeatable)")
    talk.add_argument("--chars", type=int, help="the character budget (each program's, with --program)")
    talk.add_argument("--sessions", type=int, help="how many of the newest Manager conversations to read")
    talk.add_argument("--per-turn", type=int, help="cap each turn at this many characters; 0 keeps turns whole")
    mode = commands.add_parser("mode")
    mode.add_argument("program", nargs="?")
    mode.add_argument("--show", action="store_true")
    mode.add_argument("--bar")
    mode.add_argument("--grill", choices=("off", "auto", "required"))
    wake = commands.add_parser("wake")
    wake.add_argument("target")
    wake.add_argument("--at", required=True, help="the ISO-8601 UTC instant the wake becomes due")
    wake.add_argument("--file", required=True, help="the wake body: a UTF-8 file, or - for stdin")
    importer = commands.add_parser("import-legacy")
    importer.add_argument("--flip", action="store_true")
    importer.add_argument("--dry-run", action="store_true")
    importer.add_argument("--manager-transitions-file", metavar="F",
                          help="Step 4 JSON mapping: session ID to last_input and confirmed canonical launcher")
    commands.add_parser("sweep")
    for command in ("close", "confirm", "overrule", "wipe"):
        fate = commands.add_parser(command)
        fate.add_argument("ruling")
        fate.add_argument("--by-turn")
        prose_flag(fate, "--note")
    for command in commands.choices.values():
        command.add_argument("--json", action="store_true")
    return parser


# @beacon[
#   id=opc-memory@desk_main,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Dispatches every live Desk handler onto engine.desk, plus the additive offline import-legacy with optional Step 4 Manager transition witnesses and the protocol-gated sweep. Keeps existing exits and maps both a Desk that is not live (CutoverNotLive) and a Mail authority that is not live (MailNotLive) to 75, a stale breaking-epoch build (StaleBuildError) to structured JSON {"ok": false, "error": {"code": "stale_build"}} and exit 75, and CutoverBlocked to 1; no legacy Git or Store 3 read precedes a command's own work.,
# ]
def main(argv=None):
    from engine.desk import CutoverNotLive, CutoverBlocked
    from engine.store import StaleBuildError
    args = build_parser().parse_args(argv)
    try:
        cfg = config.load()
        fn = {"run": cmd_run, "status": cmd_status, "rule": cmd_rule, "ask-proxy": cmd_ask_proxy,
              "finish": cmd_finish, "cards": cmd_cards, "settled": cmd_settled, "history": cmd_history,
              "conversation": cmd_conversation, "mode": cmd_mode, "explain": cmd_explain,
              "wake": cmd_wake, "import-legacy": cmd_import_legacy, "sweep": cmd_sweep}.get(
                  args.command, cmd_fate)
        return fn(args, cfg)
    except StaleBuildError as error:
        print(json.dumps({"ok": False, "error": {"code": "stale_build", "message": str(error)}}))
        return 75
    except (CutoverNotLive, MailNotLive) as error:
        print("NOT LIVE: " + str(error), file=sys.stderr)
        return 75
    except CutoverBlocked as error:
        print("BLOCKED: " + str(error), file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, yaml.YAMLError, FileNotFoundError) as error:
        print("BAD INPUT: " + str(error), file=sys.stderr)
        return 2
    except Exception as error:
        print("FAILED: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
