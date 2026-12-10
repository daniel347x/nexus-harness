"""Dan's Desk: one fresh seat per batch, committed stamped rulings and cards.

Commands accept (args, cfg), returning §10's exit code. External boundaries are
keyword-injectable for tests: start_seat, caller_details, writer, steer, ingest,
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
import inspect
import io
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory import config, desk_records as records, formats, gitwriter, l45_files, manager_turns, seats, store
from memory.gitwriter import MemoryWriter, Queued, RequestFailed
import claude_crunch
from oc_export_git import Repo
from engine.desk import DeliverySeam, Desk
from engine.desk.delivery import process_alive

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


def update_run(rdir, mutator):
    """Atomic read-modify-replace on <run_dir>/run.json under <run_dir>/run.lock (never nested around writer/requests locks)."""
    return gitwriter.update_run_json(Path(rdir), mutator)


def read_run(cfg, name=None):
    root = Path(cfg["state_dir"]) / "desk/runs"
    if name is None:
        names = sorted(root.glob("DK-*/run.json"))
        if not names:
            raise ValueError("no Desk run yet")
        return names[-1].parent, read_json(names[-1])
    path = run_dir(cfg, name)
    return path, read_json(path / "run.json")


# @beacon[
#   id=opc-memory@desk_allocate,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Allocates Desk-NNN and DR-YYYYMMDD-NNN counters under counters.json.lock; every DR allocation runs git ls-tree on the UTC day folder plus a working-tree glob, and a cold-start desk counter runs git grep over HEAD plus rglob of every working-tree ruling file in nexus_data.,
# ]
def allocate(cfg, key, *, day=None):
    """Allocate Desk and DR counters under the specified local counters lock."""
    state = Path(cfg["state_dir"])
    state.mkdir(parents=True, exist_ok=True)
    with (state / "counters.json.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = state / "counters.json"
        counters = read_json(path) if path.exists() else {}
        highest = int(counters.get(key, 0))
        nexus = Path(cfg["nexus_data"])
        if key == "desk" and key not in counters:
            text = git(nexus, "grep", "-h", "-E", r"desk:.*Desk-[0-9]{3,}", "HEAD", "--",
                       "memory/rulings", check=False)
            folder = nexus / "memory/rulings"
            if folder.exists():
                text += "\n".join(p.read_text(encoding="utf-8") for p in folder.rglob("*.md"))
            highest = max([highest, *[int(n) for n in re.findall(r"\bdesk:\s*['\"]?Desk-(\d{3,})", text)]])
        elif day:
            rel = f"memory/rulings/{day[:4]}/{day[4:6]}/{day[6:8]}"
            names = git(nexus, "ls-tree", "-r", "--name-only", "HEAD", "--", rel)
            folder = nexus / rel
            if folder.exists():
                names += "\n" + "\n".join(p.name for p in folder.glob("DR-*.md"))
            highest = max([highest, *[int(n) for n in re.findall(rf"DR-{day}-(\d+)", names)]])
        counters[key] = highest + 1
        write_json(path, counters)
        return highest + 1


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


# @beacon[
#   id=opc-memory@desk_first_message,
#   slice_labels=opc-memory,opc-desk-delivery,
#   kind=ast,
#   comment=Composes every Desk run's first message: identity and run commands; the permission page and the Desk page (workflowy.desk_page: Dan's standing instructions that every run reads before it decides anything; their content lives only on that page); each accepted item with its program's bar and Grill Me mode; the horizon path; then the conversation feed.,
# ]
def first_message(batch, run, label, path, cfg, modes, session, feed=None):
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
             f"Finish: oc.sh desk finish --run {run}", ""]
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
    cfg["engine_store_path"] and closed here. A missing store file is a plain StoreError, never a second gate.
    """
    if desk is not None:
        desk.require_live()
        yield desk
        return
    d = Desk.reader(cfg.get("engine_store_path")) if read_only else Desk.open(cfg.get("engine_store_path"))
    try:
        d.require_live()
        yield d
    finally:
        d.close()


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


def _run_offer(run: Mapping) -> dict | None:
    """Offer descriptor carried by an offered run's run.json (or None for a hand-started run)."""
    raw = run.get("offer")
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        return {**raw, "run": raw.get("run") or run.get("run")}
    return None


def _with_engine_store(engine_store, fn):
    if engine_store is not None:
        return fn(engine_store)
    from engine.store import Store
    with Store.open() as opened:
        return fn(opened)


# @beacon[
#   id=opc-memory@desk_run,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Starts one Desk batch through memory.seats (which owns birth attribution): loads modes and conversation feed, allocates Desk-NNN, writes batch.json, cards.json, run.json and conversation.md in desk/runs, preallocates backend session and first-input ids, runs offer CAS (offering to claimed to accepted or released), and preserves allocator notices and dry-run behavior.,
# ]
def cmd_run(args, cfg, *, start_seat=None, caller_details=None, conversation=None,
            engine_store=None, new_execution_id=None):
    with _open_live_desk(cfg, read_only=True):
        pass
    if reason := caller_allowed(caller_details=caller_details, categories=("terminal", "manager", "desk", "other")):
        print("REFUSED: " + reason)
        return 1
    offer_in = _offer_spec(args)
    batch = load_batch(args)
    modes = records.load_modes(cfg["nexus_data"])
    feed = (conversation or conversation_feed)(cfg, batch_programs(batch))
    dry = args.dry_run
    items = []
    for item in batch["items"]:
        target = target_of(item)
        if target.get("role") and not _desk_accepts_role(item, target):
            items.append({"ref": item["ref"], "accepted": False,
                          "why": f"role target ({target['role']}): answered by the Manager as before"})
        else:
            items.append({"ref": item["ref"], "accepted": True, "outcome": None, "ruling": None, "sent": None})
    if dry:
        run = "DK-… (dry run)"
        label = "Desk-NNN (dry run)"
        print(first_message(batch, run, label, run_dir(cfg, run), cfg, modes, "cc-… (dry run)", feed))
        return 0
    if offer_in is not None and not any(item["accepted"] for item in items):
        record = {"format": "desk-run/1", "run": None, "desk": None, "session": None, "state": "none accepted",
                  "batch": batch.get("batch"), "items": items, "reply_lines": []}
        emit(record, args)
        return 0
    run = "DK-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    label = f"Desk-{allocate(cfg, 'desk'):03d}"
    path = run_dir(cfg, run)
    # A second launch in the same second gets the next UTC second-shaped id.
    while path.exists():
        stamp = datetime.strptime(run[3:], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).timestamp() + 1
        run = "DK-" + datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y%m%d-%H%M%S")
        path = run_dir(cfg, run)
    for child in ("drafts", "rounds"):
        (path / child).mkdir(parents=True, exist_ok=True)
    eid = None
    first_input_uuid = None
    offer = None
    if offer_in is not None:
        if new_execution_id is None:
            eid, first_input_uuid = seats.new_input_ids(cfg["seats"]["desk"].get("agent"))
        else:
            eid = new_execution_id()
            first_input_uuid = str(uuid.uuid4())
        offer = {**offer_in, "run": run}
    run_record = {"format": "desk-run/1", "run": run, "desk": label, "session": eid, "state": "starting",
                  "batch": batch.get("batch"), "started_at": records.iso(), "finished_at": None, "items": items,
                  "reply_lines": [f"{item['ref']} (noted)" for item in items if item["accepted"]],
                  "desk_session": eid, "proxy_session": None, "offer": offer,
                  **({"first_input_uuid": first_input_uuid} if first_input_uuid is not None else {}),
                  "mode_by_program": {str(item.get("program")): records.mode_for(modes, item.get("program"))
                                      for item in batch["items"]}}
    write_json(path / "batch.json", batch)
    write_json(path / "cards.json", [])
    write_json(path / "run.json", run_record)
    (path / "conversation.md").write_text(feed + "\n", encoding="utf-8")   # what the Desk saw, on record
    if offer is not None:
        from engine.seats import batch as seats_batch
        accepted_refs = [item["ref"] for item in items if item["accepted"]]
        claimed = _with_engine_store(
            engine_store,
            lambda st: seats_batch.claim_offer(
                st, role=offer["role"], batch_id=offer["batch"], token=offer["token"],
                run=run, label=label, session=eid, first_input_uuid=first_input_uuid,
                accepted_refs=accepted_refs,
            ),
        )
        if claimed is not True:
            run_record["state"] = "withdrawn" if claimed is False else "none accepted"
            run_record["why"] = ("offer claim failed: batch moved before launch" if claimed is False
                                 else "no offered items accepted")
            write_json(path / "run.json", run_record)
            emit(run_record, args)
            if not args.json and claimed is False:
                print("WITHDRAWN: " + run_record["why"], file=sys.stderr)
            return 1 if claimed is False else 0

    def with_id(seat_eid):
        update_run(path, lambda cur: cur.update(session=seat_eid, desk_session=seat_eid))
        return first_message(batch, run, label, path, cfg, modes, seat_eid, feed)

    launch_kwargs = {**cfg["seats"]["desk"], "extra_labels": {"run": run, "desk": label}}
    if offer is not None:
        launch_kwargs["new_execution_id"] = lambda: eid
        launch_kwargs["message_uuid"] = first_input_uuid
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            seat = (start_seat or seats.start_seat)("desk", path, with_id, **launch_kwargs)
        # The seat can already be writing its receipts; merge the session fields
        # into its current record under run.lock rather than overwriting it.
        def _mark_running(cur):
            cur.update(session=seat["execution_id"], desk_session=seat["execution_id"])
            if cur.get("state") == "starting":
                cur["state"] = "running"
        run_record, _ = update_run(path, _mark_running)
    except Exception as error:
        from oc_claude import SeatError
        if not isinstance(error, SeatError):
            raise
        if offer is not None:
            from engine.seats import batch as seats_batch
            _with_engine_store(
                engine_store,
                lambda st: seats_batch.release_offer(
                    st, role=offer["role"], batch_id=offer["batch"], token=offer["token"],
                    run=run, why=str(error), exit_code=3,
                ),
            )
        run_record, _ = update_run(path, lambda cur: cur.update(state="failed", why=str(error)))
        emit(run_record, args)
        return 3
    if offer is not None:
        from engine.seats import batch as seats_batch
        accepted = _with_engine_store(
            engine_store,
            lambda st: seats_batch.accept_offer(
                st, role=offer["role"], batch_id=offer["batch"], token=offer["token"], run=run,
            ),
        )
        if not accepted:
            run_record, _ = update_run(
                path,
                lambda cur: cur.update(state="withdrawn", why="offer was withdrawn before launch completed"),
            )
            emit(run_record, args)
            return 1
    emit(run_record, args)
    if not args.json:
        print("\n".join(run_record["reply_lines"]))
    return 0


def cmd_status(args, cfg, *, desk=None):
    """Read one Desk run and its indexed deliveries from the Desk database (or the legacy-open delivery list)."""
    with _open_live_desk(cfg, read_only=True, desk=desk) as d:
        if getattr(args, "legacy_open", False):
            rows = d.legacy_open_deliveries()
            emit({"count": len(rows), "legacy_open": rows}, args)
            return 0
        with d.store.read_snapshot() as snap:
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
            deliveries = snap.read("SELECT * FROM desk_deliveries WHERE run_id=? ORDER BY delivery_key", (run_id,))
            active_work = snap.read(
                "SELECT COUNT(*) FROM desk_deliveries WHERE state IN ('pending','claimed','dispatched','uncertain')"
                " AND legacy_imported = 0")[0][0]
            legacy_open_count = snap.read(
                "SELECT COUNT(*) FROM desk_deliveries WHERE legacy_imported = 1"
                " AND state IN ('pending','claimed','dispatched','uncertain','failed')")[0][0]
        emit({"run": dict(run_row), "items": [dict(r) for r in items],
              "deliveries": [dict(r) for r in deliveries], "active_work": active_work,
              "legacy_open_count": legacy_open_count}, args)
        return 0


# @beacon[
#   id=opc-memory@desk_steer,
#   slice_labels=opc-memory,opc-desk-delivery,
#   kind=ast,
#   comment=Runs oc_steer in-process for Desk delivery, attaching on_dispatch and on_delivered hooks so S10.2 durably binds (conversation, backend, message_id, message_sha256) before the first possible native write.,
# ]
def steer(argv, *, on_dispatch=None, on_delivered=None):
    """Use the existing steer owner in process, attaching exact-receipt dispatch hooks."""
    import oc_steer
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            ns = oc_steer.build_parser().parse_args(argv)
            if on_dispatch is not None:
                ns.on_dispatch = on_dispatch
            if on_delivered is not None:
                ns.on_delivered = on_delivered
            rc = asyncio.run(oc_steer.run(ns))
        except SystemExit as error:
            rc = error.code if isinstance(error.code, int) else 1
    return int(rc or 0), buf.getvalue()


def _invoke_steer(fn, argv, *, on_dispatch=None):
    if fn is steer:
        return steer(argv, on_dispatch=on_dispatch)
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(argv)
    if "on_dispatch" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    ):
        return fn(argv, on_dispatch=on_dispatch)
    return fn(argv)


def _is_definite_pre_send_refusal(rc: int, output: str) -> bool:
    if not rc:
        return False
    return bool(re.search(
        r"NOT SENT:|nothing of this message reached|nothing was sent|nothing was delivered|nothing sent|REFUSED:",
        output or "",
        re.I,
    ))


def _ensure_message_file(rec: dict) -> None:
    payload = rec.get("payload") or {}
    msg_path = payload.get("message_path")
    body = payload.get("composed_message")
    if msg_path and isinstance(body, str):
        target = Path(msg_path)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix="." + target.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(body)
                os.replace(tmp, target)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise


# @beacon[
#   id=opc-memory@deliver_rule_request,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Delivers or reconciles one committed Desk rule request outside writer.lock (called by cmd_rule and detached cmd_deliver_request): acquires exclusive claim_delivery, binds target and message_sha256 via on_dispatch before native steer writes, reconciles post-dispatch crashes via Door.look without blind resend, advances delivered receipts to done, or retains uncertain deliveries in requests/active/.,
# ]
def deliver_rule_request(cfg, request_id: str, *, steer_fn=None, wait_s: float = 900.0,
                         unit: str | None = None, adapter_for=None, standing_fn=None) -> tuple[str, dict | None]:
    """Deliver or reconcile one committed rule request outside writer.lock under exclusive claim_delivery."""
    state_dir = Path(cfg["state_dir"])
    nexus_path = Path(cfg["nexus_data"])
    deadline = time.monotonic() + float(wait_s)

    while True:
        status, rec = gitwriter.claim_delivery(state_dir, request_id, unit=unit)
        if status == "busy":
            if unit is not None:
                return "busy", rec
            if time.monotonic() >= deadline:
                raise Queued(request_id, gitwriter._request_identity(rec or {"id": request_id}), "delivering")
            time.sleep(0.05)
            continue

        if status == "done":
            receipt = ((rec or {}).get("delivery") or {}).get("receipt") or {}
            return str(receipt.get("state") or "delivered"), rec

        if status == "delivered":
            final = gitwriter.advance_delivered(nexus_path, state_dir, request_id, standing_fn=standing_fn)
            receipt = ((final or rec or {}).get("delivery") or {}).get("receipt") or {}
            return str(receipt.get("state") or "delivered"), final

        if status == "uncertain":
            final = gitwriter.ensure_uncertain_side_effects(nexus_path, state_dir, rec, standing_fn=standing_fn)
            return "uncertain", final

        if status in ("failed", "missing", "pending"):
            return status, rec

        delivery = (rec or {}).get("delivery") or {}
        if status == "recover" and delivery.get("dispatched") is not None:
            # Post-dispatch crash: query ONLY the bound (conversation, backend, message_id), never blind resend.
            final = gitwriter.reconcile_delivery(
                nexus_path, state_dir, request_id,
                adapter_for=adapter_for, standing_fn=standing_fn,
            )
            fstate = (final or {}).get("state")
            if fstate == "done":
                receipt = ((final or {}).get("delivery") or {}).get("receipt") or {}
                return str(receipt.get("state") or "delivered"), final
            if fstate == "uncertain":
                return "uncertain", final
            if unit is not None:
                return str(fstate or "delivering"), final
            raise Queued(request_id, gitwriter._request_identity(final or rec), str(fstate or "delivering"))

        # status == "claimed" or ("recover" with dispatched is None): pre-dispatch, safe to run steer once.
        _ensure_message_file(rec)
        argv = list(delivery.get("argv") or [])

        def on_dispatch(info: dict) -> None:
            gitwriter.record_dispatched(state_dir, request_id, info)

        try:
            rc, output = _invoke_steer(steer_fn or steer, argv, on_dispatch=on_dispatch)
            state = send_state(rc, output)
        except Exception as error:  # noqa: BLE001
            cur = gitwriter.read_request(state_dir, request_id) or rec
            dispatched = ((cur or {}).get("delivery") or {}).get("dispatched")
            if dispatched is None:
                gitwriter.mark_delivered(
                    state_dir, request_id,
                    state="failed", at=records.iso(), output=str(error), clear_dispatched=True,
                )
                final = gitwriter.advance_delivered(nexus_path, state_dir, request_id, standing_fn=standing_fn)
                return "failed", final
            # Exception after on_dispatch persisted target binding: reconcile bound target, never resend!
            final = gitwriter.reconcile_delivery(
                nexus_path, state_dir, request_id,
                adapter_for=adapter_for, standing_fn=standing_fn,
            )
            fstate = (final or {}).get("state")
            if fstate == "done":
                receipt = ((final or {}).get("delivery") or {}).get("receipt") or {}
                return str(receipt.get("state") or "delivered"), final
            if fstate == "uncertain":
                return "uncertain", final
            if unit is not None:
                return str(fstate or "delivering"), final
            raise Queued(request_id, gitwriter._request_identity(final or cur), str(fstate or "delivering"))

        cur = gitwriter.read_request(state_dir, request_id) or rec
        dispatched = ((cur or {}).get("delivery") or {}).get("dispatched")
        at = records.iso()
        if state in ("delivered", "queued", "logged"):
            gitwriter.mark_delivered(state_dir, request_id, state=state, at=at, output=output)
            final = gitwriter.advance_delivered(nexus_path, state_dir, request_id, standing_fn=standing_fn)
            return state, final
        if state == "failed" and (dispatched is None or _is_definite_pre_send_refusal(rc, output)):
            gitwriter.mark_delivered(state_dir, request_id, state="failed", at=at, output=output,
                                     clear_dispatched=True)
            final = gitwriter.advance_delivered(nexus_path, state_dir, request_id, standing_fn=standing_fn)
            return "failed", final
        # Synchronous uncertain outcome or unproved post-dispatch failure: keep in active/ as uncertain.
        updated = gitwriter.mark_uncertain(state_dir, request_id, at=at, output=output)
        final = gitwriter.ensure_uncertain_side_effects(
            nexus_path, state_dir, updated or cur, standing_fn=standing_fn,
        )
        return "uncertain", final


# @beacon[
#   id=opc-memory@desk_steer_argv,
#   slice_labels=opc-memory,opc-desk-delivery,opc-addressing,
#   kind=ast,
#   comment=Builds oc.sh steer argv for a Desk ruling: emits role:allocator for offered allocator own notices (refusing other role targets), socket:[ap:S] or session:<sid> with optional --fallback-program (and --socket for socket targets), or program:[ap:P], with zero --sid/--force (legacy steer --sid rows normalize to session:<sid> + --fallback-program).,
# ]
def steer_argv(item, label, outcome, path):
    """Send a Desk ruling through the existing queue, including an idle-only native Conductor."""
    import oc_steer
    address = target_of(item)
    fallback_program = address.get("fallback_program")
    if address.get("role"):
        if not _desk_accepts_role(item, address):
            raise ValueError("a role target stays with the Manager")
        argv = [f"role:{address['role']}"]
    else:
        target = str(address.get("target") or "")
        if address.get("sid") and not target.startswith(("socket:", "session:")):
            if target:
                fallback_program = fallback_program or target
            argv = [f"session:{address['sid']}"]
        else:
            argv = [target]
    if hasattr(oc_steer, "DESK_PERMISSION"):
        argv += ["--desk", label.split("-")[1]]
        argv += ["--asks"] if outcome == "returned" else ["--rules", "--under", oc_steer.DESK_PERMISSION]
    else:
        argv += ["--asks"]
    argv += ["--queue", "--record", "--file", str(path)]
    if address.get("role"):
        return argv
    if fallback_program and argv[0].startswith(("socket:", "session:")):
        argv += ["--fallback-program", fallback_program]
    if address.get("socket"):
        argv += ["--socket", address["socket"]]
    return argv


def manager_argv(label, path):
    """Queue a Desk message to the primary, never through the Inbox or back as a new item."""
    return ["--manager", "primary", "--desk", label.split("-")[1], "--asks", "--queue", "--file", str(path)]


def send_state(rc, output):
    """Keep a possible native Send query-only; an unsent failure remains retryable."""
    if re.search(r"NOT confirmed|unknown Send outcome|receipt .* has state (?:consumption_)?unknown", output, re.I):
        return "uncertain"
    if rc:
        return "failed"
    if re.search(r"log(?:ged)? only", output, re.I):
        return "logged"
    return "queued" if re.search(r"\b(queued|pending)\b", output, re.I) else "delivered"


def commit_message(subject, reason, session, level=5):
    return f"memory · {subject}\n\nReason: {reason}\nLevel: {level}\nWritten-By: {session}\n"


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
#   comment=Enforces batch.confirm_offer first for offered runs (withdrawn exits 1 writing nothing; hand-started runs skip it), adopts any existing active or projected (run, item) request before evaluating quotes via open_index and allocating a DR id, submits one deduplicated durable rule request (carrying offer and delivery) via MemoryWriter (maintaining open-cards.json in the same commit for card outcomes), projects requested into run.json under the run folder's run.lock, commits via Repo.foreground(), delivers outside writer.lock through deliver_rule_request, spawns detached level-5 ingest (oc-desk-ingest-) recording level5_ingest, and returns immediately (exit 4 queued on wait expiry, exit 1 on failed, uncertain or refusal).,
# ]
def cmd_rule(args, cfg, *, caller_details=None, writer=None, steer_fn=None, ingest=None, spawn=None, db=None,
             attention=None, engine_store=None, lock_wait_s: float = 900.0, adapter_for=None, standing_fn=None):
    """Persist one durable request per (run, item) before any wait, commit, deliver, and spawn detached L5 ingest."""
    with _open_live_desk(cfg, read_only=True):
        pass
    if reason := caller_allowed(args.run, caller_details=caller_details):
        print("REFUSED: " + reason)
        return 1
    path, run = read_run(cfg, args.run)
    offer = _run_offer(run)
    if not args.dry_run and offer is not None:
        from engine.seats import batch as seats_batch
        if _with_engine_store(engine_store, lambda st: seats_batch.confirm_offer(st, offer)) != "ok":
            print("REFUSED: offer withdrawn; this Desk run no longer owns its batch")
            return 1
    draft = formats._load(Path(args.file).read_text(encoding="utf-8"))
    reasons = records.validate_draft(draft)
    if reasons:
        print("\n".join("REFUSED: " + reason for reason in reasons))
        return 1
    batch = read_json(path / "batch.json")
    item = next((i for i in batch["items"] if i["ref"] == draft["item"]), None)
    accepted = next((i for i in run["items"] if i["ref"] == draft["item"] and i["accepted"]), None)
    if item is None or accepted is None:
        print("REFUSED: item is not an accepted item of this run")
        return 1
    state_dir = Path(cfg["state_dir"])
    mw = writer or MemoryWriter(cfg["nexus_data"], state_dir, engine_store=engine_store)
    req = None
    evaluation = None

    # Pre-projection discovery BEFORE allocating a DR id: adopt any existing active or projected (run, item).
    if not args.dry_run:
        existing = gitwriter.find_existing_rule(state_dir, run["run"], draft["item"])
        if existing is not None:
            if existing.get("already_projected"):
                proj_item = existing.get("item") or {}
                sent = str(proj_item.get("sent") or "none")
                emit({
                    "ruling": proj_item.get("ruling"),
                    "outcome": proj_item.get("outcome"),
                    "bar_met": None,
                    "sent": sent,
                    "level5_ingest": run.get("level5_ingest"),
                }, args)
                return 1 if sent in ("failed", "uncertain") else 0
            req = existing

    if req is None:
        modes = records.load_modes(cfg["nexus_data"])
        modes["fresh_days"] = cfg.get("fresh_days", 30)
        effective_draft = {**draft, "program": item.get("program")}
        index = db if db is not None else store.open_index(cfg=cfg)
        try:
            evaluation = records.evaluate(effective_draft, index, modes)
        finally:
            if db is None:
                index.close()
        if not evaluation.allowed:
            print("\n".join("REFUSED: " + reason for reason in evaluation.reasons))
            return 1
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        rid = f"DR-{day}-NNN" if args.dry_run else f"DR-{day}-{allocate(cfg, 'DR-' + day, day=day):03d}"
        outcome = draft["outcome"]
        addr = target_of(item)
        to_addr = f"role:{addr['role']}" if addr.get("role") else addr.get("target")
        to, voice = (("primary", "asks") if outcome == "to-manager" else
                     (to_addr, "writes" if outcome == "returned" else "rules, under " + DESK_PERMISSION))
        ruling = records.build_ruling(draft, evaluation, item, ruling_id=rid, desk=run["desk"], run=run["run"],
            session=run.get("session") or "starting", to=to, label=f"{run['desk']} {voice}")
        ruling["grill"]["proxy_session"] = run.get("proxy_session")
        priority = (attention or records.desk_attention)(draft, item, evaluation)
        if priority is None:
            ruling.pop("attention", None)
        else:
            ruling["attention"] = priority
        text = formats.render_ruling(ruling)
        message = records.compose_message(ruling)
        if args.dry_run:
            print(text + "\n## Composed message\n" + message)
            return 0
        rel = formats.ruling_path(rid, item.get("program"), draft["title"])
        msg = commit_message(f"L5 · {rid} · {draft['outcome']} · {item.get('program')}",
                             f"oc.sh desk rule ({run['desk']}, run {run['run']})", "desk " + (run.get("session") or "starting"))
        delivery = None
        message_path = None
        if outcome in records.TO_PROGRAM or outcome == "to-manager":
            message_path = path / "drafts" / (rid + ".message.txt")
            message_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=message_path.parent, prefix="." + message_path.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(message)
                os.replace(tmp, message_path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
            argv = (manager_argv(run["desk"], message_path) if outcome == "to-manager"
                    else steer_argv(item, run["desk"], outcome, message_path))
            delivery = {
                "argv": argv,
                "claim": None,
                "dispatched": None,
                "reconcile_checks": 0,
                "receipt": None,
                "uncertain_raised": False,
            }
        req = mw.submit(
            "rule",
            f"rule:{run['run']}:{draft['item']}",
            {
                "run": run["run"],
                "item_ref": draft["item"],
                "ruling_id": rid,
                "outcome": outcome,
                "state": ruling["state"],
                "path": rel,
                "content": text,
                "message": msg,
                "sent_at": records.iso(),
                "desk": run["desk"],
                "session": run.get("session") or "starting",
                "composed_message": message,
                "message_path": str(message_path) if message_path is not None else None,
            },
            dedupe=True,
            offer=offer,
            delivery=delivery,
        )
        if req.get("already_projected"):
            proj_item = req.get("item") or {}
            sent = str(proj_item.get("sent") or "none")
            emit({
                "ruling": proj_item.get("ruling"),
                "outcome": proj_item.get("outcome"),
                "bar_met": evaluation.bar_met,
                "sent": sent,
                "level5_ingest": run.get("level5_ingest"),
            }, args)
            return 1 if sent in ("failed", "uncertain") else 0

    eff_payload = req.get("payload") or {}
    eff_rid = eff_payload.get("ruling_id")
    eff_outcome = eff_payload.get("outcome")

    # Project both request_id and ruling_id (state: requested) under <run_dir>/run.lock before waiting.
    gitwriter.project_rule_requested(state_dir, req)

    try:
        done = mw.complete(req["id"], wait_s=lock_wait_s, engine_store=engine_store)
    except Queued as queued:
        print(f"queued · {queued.identity}")
        return 4
    except RequestFailed as failed:
        if failed.withdrawn:
            print("REFUSED: offer withdrawn; this Desk run no longer owns its batch")
            return 1
        print("FAILED: " + failed.error, file=sys.stderr)
        return 1

    # Post-commit delivery outside writer.lock.
    if done.get("delivery") is None:
        state = "none"
    else:
        try:
            state, _ = deliver_rule_request(
                cfg, req["id"],
                steer_fn=steer_fn, wait_s=lock_wait_s,
                adapter_for=adapter_for, standing_fn=standing_fn,
            )
        except Queued as queued:
            print(f"queued · {queued.identity}")
            return 4
        if state == "logged":
            print("The message was logged only, not delivered; it waits in oc.sh desk cards --open"
                  if eff_outcome == "to-manager" else "The message was logged only, not delivered.")

    try:
        l5 = (ingest(cfg) if ingest is not None else ingest_level5(cfg, spawn=spawn))
    except Exception as error:
        l5 = {"started": None, "error": str(error)}
    update_run(path, lambda cur: cur.__setitem__("level5_ingest", l5))
    emit({
        "ruling": eff_rid,
        "outcome": eff_outcome,
        "bar_met": evaluation.bar_met if evaluation is not None else None,
        "sent": state,
        "level5_ingest": l5,
    }, args)
    return 1 if state in ("failed", "uncertain") else 0


_RULINGS_CACHE_VERSION = "2"
_RULINGS_CACHE_DDL = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS rulings (
        path TEXT PRIMARY KEY,
        blob TEXT NOT NULL,
        day TEXT,
        outcome TEXT,
        state TEXT,
        record_json TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS rulings_outcome_state ON rulings (outcome, state)",
    "CREATE INDEX IF NOT EXISTS rulings_day ON rulings (day)",
)


def _path_day(path: str) -> str | None:
    match = re.match(r"memory/rulings/(\d{4})/(\d{2})/(\d{2})/", path)
    return "".join(match.groups()) if match else None


def _matches_filters(ruling: dict, *, outcomes=None, states=None, exclude_states=None) -> bool:
    if outcomes is not None and ruling.get("outcome") not in outcomes:
        return False
    if states is not None and ruling.get("state") not in states:
        return False
    if exclude_states is not None and ruling.get("state") in exclude_states:
        return False
    return True


def _parse_ls_tree(raw: bytes, *, only_md: bool) -> list[tuple[str, str]]:
    entries = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, _, rel = item.partition(b"\t")
        parts = meta.split()
        if len(parts) < 3 or parts[1] != b"blob":
            continue
        path = rel.decode("utf-8", "replace")
        if only_md and not path.endswith(".md"):
            continue
        entries.append((parts[2].decode("ascii"), path))
    return entries


def _day_folders_since(nexus, since_day: str) -> list[str]:
    """Return sorted committed memory/rulings/YYYY/MM/DD folders >= since_day without listing older files."""
    raw = git(nexus, "ls-tree", "-r", "-d", "-z", "--name-only", "HEAD", "--", "memory/rulings", binary=True)
    folders = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        path = item.decode("utf-8", "replace")
        match = re.fullmatch(r"memory/rulings/(\d{4})/(\d{2})/(\d{2})", path)
        if match and "".join(match.groups()) >= since_day:
            folders.append(path)
    return sorted(folders)


def _ls_ruling_blobs_in_folders(nexus, folders: list[str]) -> list[tuple[str, str]]:
    """Return [(blob_sha, path)] for committed .md rulings only inside the named day folders, in sorted path order."""
    unique = sorted(dict.fromkeys(folders))
    if not unique:
        return []
    rev = git(nexus, "rev-parse", "--verify", "HEAD").strip() if len(unique) > 200 else "HEAD"
    entries: list[tuple[str, str]] = []
    for start in range(0, len(unique), 200):
        raw = git(nexus, "ls-tree", "-r", "-z", rev, "--", *unique[start:start + 200], binary=True)
        entries.extend(_parse_ls_tree(raw, only_md=True))
    return entries


def _basename_ruling_id(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if not name.endswith(".md"):
        return None
    stem = name[:-3]
    return stem.split("--", 1)[0] if "--" in stem else stem


def _ls_ruling_blobs(nexus, *, paths=None, tree=None) -> list[tuple[str | None, str]]:
    """Return [(blob_sha, path)] for committed .md ruling blobs at HEAD (or a pinned tree SHA), in tree order."""
    if paths is None:
        if tree is not None:
            raw = git(nexus, "ls-tree", "-r", "-z", tree, binary=True)
            return [(blob, "memory/rulings/" + path) for blob, path in _parse_ls_tree(raw, only_md=True)]
        raw = git(nexus, "ls-tree", "-r", "-z", "HEAD", "--", "memory/rulings", binary=True)
        return _parse_ls_tree(raw, only_md=True)
    unique = list(dict.fromkeys(paths))
    if not unique:
        return []
    rev = git(nexus, "rev-parse", "--verify", "HEAD").strip() if len(unique) > 200 else "HEAD"
    by_path: dict[str, str] = {}
    for start in range(0, len(unique), 200):
        raw = git(nexus, "ls-tree", "-r", "-z", rev, "--", *unique[start:start + 200], binary=True)
        for blob, path in _parse_ls_tree(raw, only_md=False):
            by_path[path] = blob
    return [(by_path.get(path), path) for path in unique]


def _batch_blobs(nexus, entries: list[tuple[str | None, str]]) -> list[tuple[str, str | None]]:
    """Read committed blobs in one git cat-file --batch subprocess, keyed by blob SHA."""
    unique_blobs = list(dict.fromkeys(blob for blob, _ in entries if blob is not None))
    texts: dict[str, str | None] = {}
    if unique_blobs:
        raw = git(nexus, "cat-file", "--batch", binary=True,
                  input_bytes=("".join(blob + "\n" for blob in unique_blobs)).encode("ascii"))
        stream = io.BytesIO(raw)
        for blob in unique_blobs:
            header = stream.readline().decode("utf-8", "replace").rstrip("\n")
            if header.endswith(" missing"):
                texts[blob] = None
                continue
            _, kind, size_text = header.split()
            data = stream.read(int(size_text))
            if stream.read(1) != b"\n":
                raise RuntimeError("git cat-file returned an incomplete object")
            texts[blob] = data.decode("utf-8", "replace") if kind == "blob" else None
    return [(path, None if blob is None else texts.get(blob)) for blob, path in entries]


def _query_cached_rulings(conn, *, since_day=None, outcomes=None, states=None, exclude_states=None):
    clauses, params = [], []
    if since_day:
        clauses.append("(day IS NULL OR day >= ?)")
        params.append(since_day)
    if outcomes is not None:
        vals = tuple(outcomes)
        if not vals:
            return []
        clauses.append(f"outcome IN ({','.join('?' * len(vals))})")
        params.extend(vals)
    if states is not None:
        vals = tuple(states)
        if not vals:
            return []
        clauses.append(f"state IN ({','.join('?' * len(vals))})")
        params.extend(vals)
    if exclude_states is not None:
        vals = tuple(exclude_states)
        if vals:
            clauses.append(f"(state IS NULL OR state NOT IN ({','.join('?' * len(vals))}))")
            params.extend(vals)
    sql = "SELECT path, record_json FROM rulings"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY path"
    return [(row[0], json.loads(row[1])) for row in conn.execute(sql, params)]


def _try_warm_read(conn, repo_key, tree, *, since_day=None, outcomes=None, states=None, exclude_states=None):
    """Read a matching clean tree inside one WAL read snapshot, or return (None, hint_tree, hint_cached, needs_schema)."""
    conn.execute("BEGIN")
    try:
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta"))
        except sqlite3.OperationalError as error:
            if "no such table" in str(error).lower():
                conn.execute("ROLLBACK")
                return None, None, {}, True
            raise
        if meta.get("version") == _RULINGS_CACHE_VERSION and meta.get("repo") == repo_key:
            if meta.get("tree") == tree:
                rows = _query_cached_rulings(conn, since_day=since_day, outcomes=outcomes,
                                             states=states, exclude_states=exclude_states)
                conn.execute("COMMIT")
                return rows, tree, {}, False
            try:
                hint_cached = dict(conn.execute("SELECT path, blob FROM rulings"))
            except sqlite3.OperationalError as error:
                if "no such table" in str(error).lower():
                    conn.execute("ROLLBACK")
                    return None, None, {}, True
                raise
            conn.execute("COMMIT")
            return None, meta.get("tree"), hint_cached, False
        conn.execute("COMMIT")
        return None, None, {}, False
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def _ensure_rulings_cache_schema(conn) -> None:
    mode = conn.execute("PRAGMA journal_mode").fetchone()
    if not mode or str(mode[0]).lower() != "wal":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("BEGIN IMMEDIATE")
    try:
        for stmt in _RULINGS_CACHE_DDL:
            conn.execute(stmt)
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def _fetch_ruling_blobs(nexus, entries, parsed, parse_errors) -> bool:
    blob_by_path = {path: blob for blob, path in entries}
    for path, text in _batch_blobs(nexus, entries):
        try:
            if text is None:
                raise RuntimeError(f"ruling not committed at HEAD: {path}")
            ruling = formats.parse_ruling_file(text)
        except (ValueError, yaml.YAMLError, RuntimeError) as error:  # FormatError is a ValueError
            parse_errors[path] = error
            continue
        try:
            encoded = json.dumps(ruling, ensure_ascii=False)
        except TypeError:
            return False
        outcome = ruling.get("outcome") if isinstance(ruling.get("outcome"), str) else None
        state = ruling.get("state") if isinstance(ruling.get("state"), str) else None
        parsed[path] = (blob_by_path[path], _path_day(path), outcome, state, encoded)
    return True


# @beacon[
#   id=opc-memory@desk_read_rulings_cached,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Read-time rebuildable SQLite cache (desk-rulings.sqlite3 in cache_dir, WAL, 2 s timeout) keyed by HEAD:memory/rulings tree SHA and (path, blob_sha): warm hits read meta and rows in one read-only WAL snapshot; misses list the exact sampled tree SHA (never re-reading mutable HEAD), fetch changed blobs outside the write lock, and reconcile live cache state + query atomically inside BEGIN IMMEDIATE (adopting a concurrent writer's newer HEAD tree when current, or reconciling deletions/missing blobs against live rows so no mixed generation can be stamped or returned); falls back to uncached batch on SQLite/IO error or missing cache_dir.,
# ]
def _read_rulings_cached(cfg, *, errors=None, since_day=None, outcomes=None, states=None, exclude_states=None):
    """Read committed rulings at HEAD via a rebuildable (path, blob_sha) SQLite cache in cache_dir,
    keyed by the HEAD:memory/rulings tree SHA so unrelated nexus-data commits never invalidate it.
    Enumerates the exact sampled tree SHA and reconciles + queries inside SQLite transactions so neither
    HEAD drift nor racing cache writers can stamp or return a mixed generation.
    Returns None when caching is unavailable so the caller falls back to the uncached batch read."""
    cache_dir = cfg.get("cache_dir")
    if not cache_dir:
        return None
    nexus = cfg["nexus_data"]
    tree = git(nexus, "rev-parse", "--verify", "-q", "HEAD:memory/rulings", check=False).strip()
    if not tree:
        return None
    cache_path = Path(cache_dir) / "desk-rulings.sqlite3"
    repo_key = str(Path(nexus).resolve())
    conn = None
    entries: list[tuple[str | None, str]] = []
    parse_errors: dict[str, Exception] = {}
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(cache_path), timeout=2, isolation_level=None)
        rows, hint_tree, hint_cached, needs_schema = _try_warm_read(
            conn, repo_key, tree, since_day=since_day,
            outcomes=outcomes, states=states, exclude_states=exclude_states,
        )
        if rows is not None:
            return rows

        # List the exact immutable tree object sampled above rather than mutable HEAD.
        entries = _ls_ruling_blobs(nexus, tree=tree)
        blob_by_path = {path: blob for blob, path in entries}
        parsed: dict[str, tuple[str | None, str | None, str | None, str | None, str]] = {}
        to_fetch = [(blob, path) for blob, path in entries if hint_cached.get(path) != blob]
        if to_fetch and not _fetch_ruling_blobs(nexus, to_fetch, parsed, parse_errors):
            return None
        to_fetch = []

        if needs_schema or (hint_tree is None and not hint_cached):
            _ensure_rulings_cache_schema(conn)
        else:
            conn.execute("PRAGMA synchronous=NORMAL")

        checked_head = False
        while True:
            if to_fetch:
                if not _fetch_ruling_blobs(nexus, to_fetch, parsed, parse_errors):
                    return None
                to_fetch = []

            conn.execute("BEGIN IMMEDIATE")
            try:
                meta = dict(conn.execute("SELECT key, value FROM meta"))
                if meta.get("version") != _RULINGS_CACHE_VERSION or meta.get("repo") != repo_key:
                    conn.execute("DELETE FROM rulings")
                    conn.execute("DELETE FROM meta")
                    conn.executemany(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                        [("version", _RULINGS_CACHE_VERSION), ("repo", repo_key)],
                    )
                    live_tree = None
                    live_cached = {}
                else:
                    live_tree = meta.get("tree")
                    if live_tree == tree:
                        rows = _query_cached_rulings(conn, since_day=since_day, outcomes=outcomes,
                                                     states=states, exclude_states=exclude_states)
                        conn.execute("COMMIT")
                        return rows
                    if live_tree is not None and live_tree != hint_tree and not checked_head:
                        conn.execute("ROLLBACK")
                        checked_head = True
                        current_tree = git(nexus, "rev-parse", "--verify", "-q",
                                           "HEAD:memory/rulings", check=False).strip()
                        if current_tree and current_tree == live_tree:
                            adopted, _, _, _ = _try_warm_read(
                                conn, repo_key, current_tree, since_day=since_day,
                                outcomes=outcomes, states=states, exclude_states=exclude_states,
                            )
                            if adopted is not None:
                                return adopted
                        continue
                    live_cached = dict(conn.execute("SELECT path, blob FROM rulings"))

                missing = [
                    (blob, path) for blob, path in entries
                    if live_cached.get(path) != blob
                    and path not in parsed
                    and path not in parse_errors
                ]
                if missing:
                    conn.execute("ROLLBACK")
                    to_fetch = missing
                    continue

                removed = [path for path in live_cached if path not in blob_by_path]
                failed_present = [path for path in parse_errors if path in live_cached]
                if removed or failed_present:
                    conn.executemany("DELETE FROM rulings WHERE path=?",
                                     [(path,) for path in removed + failed_present])
                upserts = [
                    (path, *parsed[path])
                    for path in blob_by_path
                    if path in parsed and live_cached.get(path) != parsed[path][0]
                ]
                if upserts:
                    conn.executemany(
                        "INSERT OR REPLACE INTO rulings(path, blob, day, outcome, state, record_json) "
                        "VALUES (?,?,?,?,?,?)", upserts)
                if not parse_errors:
                    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('tree', ?)", (tree,))
                elif live_tree is not None:
                    conn.execute("DELETE FROM meta WHERE key='tree'")
                rows = _query_cached_rulings(conn, since_day=since_day, outcomes=outcomes,
                                             states=states, exclude_states=exclude_states)
                conn.execute("COMMIT")
                break
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
    except (sqlite3.Error, OSError, json.JSONDecodeError):
        return None
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            with contextlib.suppress(sqlite3.Error):
                conn.close()
    for _, path in entries:
        error = parse_errors.get(path)
        if error is None:
            continue
        day = _path_day(path)
        if since_day and day and day < since_day:
            continue
        if errors is None:
            raise error
        errors.append({"path": path, "error": str(error)})
    return rows


def _since_day(cutoff):
    """UTC YYYYMMDD floor for read_rulings(since_day=…), with a 1-hour margin across UTC midnight."""
    if cutoff is None or cutoff <= 86400000:
        return None
    try:
        return (datetime.fromtimestamp(cutoff / 1000, timezone.utc) - timedelta(hours=1)).strftime("%Y%m%d")
    except (OverflowError, OSError, ValueError):
        return None


def ruling_files(cfg):
    return [path for _, path in _ls_ruling_blobs(cfg["nexus_data"])]


# @beacon[
#   id=opc-memory@desk_read_rulings,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Committed rulings at HEAD without locking; every selection reads blobs through one git cat-file --batch process (never per-file git show). Narrow ruling_id or ruling_ids lookups (cmd_fate, cmd_cards --open, cmd_explain, history --id) list only the named day folders; paths lookups (cmd_finish) read only those paths; uncached since_day reads list only day folders on or after since_day; general and windowed reads with cache_dir use desk-rulings.sqlite3 with uncached batch fallback and parse_ruling_file error collection.,
# ]
def read_rulings(cfg, *, errors=None, since_day=None, ruling_id=None, ruling_ids=None, paths=None,
                 outcomes=None, states=None, exclude_states=None):
    """Committed rulings at HEAD as (path, ruling). since_day ("YYYYMMDD") lists only day folders >= since_day.
    ruling_id / ruling_ids list only the named rulings' day folders and read only those files in one cat-file --batch.
    paths reads only those exact committed paths in one batched blob read.
    With errors (a list), a file that does not read is recorded there as {path, error} and skipped, never raised."""
    wanted_ids = None
    if ruling_id is not None or ruling_ids is not None:
        wanted_ids = []
        if ruling_id is not None:
            wanted_ids.append(ruling_id)
        if ruling_ids is not None:
            wanted_ids.extend(ruling_ids)
    if wanted_ids is None and paths is None:
        cached = _read_rulings_cached(cfg, errors=errors, since_day=since_day,
                                      outcomes=outcomes, states=states, exclude_states=exclude_states)
        if cached is not None:
            return cached
    rulings = []
    if wanted_ids is not None:
        if not wanted_ids:
            return []
        wanted_set: set[str] = set()
        folders: list[str] = []
        for rid in wanted_ids:
            match = l45_files.RULING_ID_RE.fullmatch(rid) if isinstance(rid, str) else None
            if not match:
                raise ValueError("id must be DR-YYYYMMDD-NNN")
            wanted_set.add(rid)
            day = "".join(match.groups())
            if since_day and day < since_day:
                continue
            folders.append("memory/rulings/" + "/".join(match.groups()))
        if not folders:
            return []
        candidates = _ls_ruling_blobs_in_folders(cfg["nexus_data"], folders)
        entries = [(blob, path) for blob, path in candidates if _basename_ruling_id(path) in wanted_set]
        items = _batch_blobs(cfg["nexus_data"], entries)
    elif paths is not None:
        entries = _ls_ruling_blobs(cfg["nexus_data"], paths=paths)
        if since_day:
            entries = [(blob, path) for blob, path in entries
                       if not ((day := _path_day(path)) and day < since_day)]
        items = _batch_blobs(cfg["nexus_data"], entries)
    else:
        if since_day:
            folders = _day_folders_since(cfg["nexus_data"], since_day)
            entries = _ls_ruling_blobs_in_folders(cfg["nexus_data"], folders)
        else:
            entries = _ls_ruling_blobs(cfg["nexus_data"])
        items = _batch_blobs(cfg["nexus_data"], entries)
    for path, text in items:
        try:
            if text is None:
                raise RuntimeError(f"ruling not committed at HEAD: {path}")
            ruling = formats.parse_ruling_file(text)
        except (ValueError, yaml.YAMLError, RuntimeError) as error:  # FormatError is a ValueError
            if errors is None:
                raise
            errors.append({"path": path, "error": str(error)})
            continue
        if _matches_filters(ruling, outcomes=outcomes, states=states, exclude_states=exclude_states):
            rulings.append((path, ruling))
    return rulings


# @beacon[
#   id=opc-memory@desk_sync_receipts,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Compatibility helper submitting one durable receipts request per pathed item in run.json through MemoryWriter and projecting receipt_synced under the run folder's run.lock; superseded in live paths by cmd_finish, gitwriter.advance_delivered and migrate_unsynced_runs_once.,
# ]
def sync_receipts(cfg, path, run, *, writer=None, lock_wait_s: float = 900.0):
    """Submit durable receipts requests for this run's pathed items and complete them."""
    message = commit_message(f"L5 · {run['run']} · sync receipts", "oc.sh desk finish", "desk " + str(run["session"]))
    mw = writer or MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    pathed = [item for item in (run.get("items") or []) if item.get("path")]
    if not pathed:
        updated, _ = update_run(path, lambda cur: cur.__setitem__("receipts_synced", True))
        run.update(updated)
        return
    req_ids = []
    for item in pathed:
        rid = item.get("ruling") or item["path"]
        sent_state = item.get("sent") or "none"
        req = mw.submit(
            "receipts",
            f"receipts:{run['run']}:{rid}:{sent_state}",
            {
                "run": run["run"],
                "ruling_id": item.get("ruling"),
                "item_ref": item.get("ref"),
                "path": item["path"],
                "sent": sent_state,
                "sent_at": item.get("sent_at"),
                "receipt": item.get("receipt"),
                "message": message,
            },
            dedupe=True,
        )
        if not req.get("already_projected") and req.get("id"):
            req_ids.append(req["id"])
    for req_id in req_ids:
        mw.complete(req_id, wait_s=lock_wait_s)
    # Refresh in-memory copy from disk after <run_dir>/run.lock projections.
    if (Path(path) / "run.json").exists():
        run.update(read_json(Path(path) / "run.json"))


# @beacon[
#   id=opc-memory@desk_finish,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Enforces batch.confirm_offer first for offered runs (withdrawn exits 1 writing nothing; hand-started runs skip it), submits any unsynced receipts requests, drains pending requests through MemoryWriter (committing nothing of its own), refuses while any accepted item's request remains in pending, committed, delivering or delivered, marks finished under the run folder's run.lock, reads only this run's committed rulings in batched cat-file --batch reads, queues its card notice, spawns detached explain unless the crunch file pauses automatic reports (the run stays enrolled and owed), and prints a concise one-line receipt by default (full run JSON under --json).,
# ]
def cmd_finish(args, cfg, *, caller_details=None, writer=None, steer_fn=None, spawn=None, engine_store=None,
               lock_wait_s: float = 900.0):
    """Finish once every accepted item has settled: drain pending requests, project under run.lock, send card notice."""
    with _open_live_desk(cfg, read_only=True):
        pass
    if reason := caller_allowed(args.run, caller_details=caller_details):
        print("REFUSED: " + reason)
        return 1
    path, run = read_run(cfg, args.run)
    offer = _run_offer(run)
    if offer is not None:
        from engine.seats import batch as seats_batch
        if _with_engine_store(engine_store, lambda st: seats_batch.confirm_offer(st, offer)) != "ok":
            print("REFUSED: offer withdrawn; this Desk run no longer owns its batch")
            return 1
    state_dir = Path(cfg["state_dir"])
    mw = writer or MemoryWriter(cfg["nexus_data"], state_dir, engine_store=engine_store)

    # Check whether any accepted item still lacks both a ruling and an active rule request.
    active_run_reqs = gitwriter.active_requests_for_run(state_dir, run["run"])
    active_rule_refs = {
        (r.get("payload") or {}).get("item_ref")
        for r in active_run_reqs
        if r.get("kind") == "rule" and r.get("state") != "failed"
    }
    unfinished = [
        i["ref"] for i in run["items"]
        if i["accepted"] and not i.get("ruling") and i["ref"] not in active_rule_refs
    ]
    if unfinished:
        print("REFUSED: items still need rulings: " + ", ".join(unfinished))
        return 1

    # Persist receipts requests for any already-ruled unsynced pathed items not covered by an active rule request.
    sync_msg = commit_message(f"L5 · {run['run']} · sync receipts", "oc.sh desk finish", "desk " + str(run["session"]))
    for item in run["items"]:
        if (item.get("path") and item.get("sent") is not None
                and not item.get("receipt_synced")
                and item.get("ref") not in active_rule_refs):
            rid = item.get("ruling") or item["path"]
            mw.submit(
                "receipts",
                f"receipts:{run['run']}:{rid}:{item['sent']}",
                {
                    "run": run["run"],
                    "ruling_id": item.get("ruling"),
                    "item_ref": item.get("ref"),
                    "path": item["path"],
                    "sent": item["sent"],
                    "sent_at": item.get("sent_at"),
                    "receipt": item.get("receipt"),
                    "message": sync_msg,
                },
                dedupe=True,
            )

    try:
        mw.drain_now(wait_s=lock_wait_s, engine_store=engine_store)
    except Queued as queued:
        print(f"queued · {run['run']}")
        return 4

    # Re-check active requests for this run: any item still in pending/committed/delivering/delivered blocks finish.
    still_in_flight = [
        r for r in gitwriter.active_requests_for_run(state_dir, run["run"])
        if r.get("state") in gitwriter.IN_FLIGHT_STATES
    ]
    if still_in_flight:
        names = ", ".join(
            f"{(r.get('payload') or {}).get('item_ref') or (r.get('payload') or {}).get('ruling_id') or r['id']} ({r['state']})"
            for r in still_in_flight
        )
        print("REFUSED: requests still in flight: " + names)
        return 1

    enrolled = False

    def _mark_finished(cur):
        nonlocal enrolled
        was_finished = cur.get("state") == "finished"
        enrolled = bool((cfg.get("desk_reports") or {}).get("dock")) and not was_finished and "explain" not in cur
        cur["state"] = "finished"
        cur["finished_at"] = records.iso()
        if not cur.get("items") or all(
            i.get("receipt_synced") is True for i in cur["items"] if i.get("path")
        ):
            cur["receipts_synced"] = True
        if enrolled:
            cur["explain"] = {"enrolled_at": records.iso()}

    run, _ = update_run(path, _mark_finished)
    card_ids = read_json(path / "cards.json")
    run_paths = list(dict.fromkeys(item["path"] for item in run["items"] if item.get("path")))
    mine = ([r for _, r in read_rulings(cfg, paths=run_paths) if (r.get("written") or {}).get("run") == run["run"]]
            if run_paths else [])
    seen_ids = {r["id"] for r in mine}
    extra_ids = list(dict.fromkeys(
        rid for rid in [*(item.get("ruling") for item in run["items"]), *card_ids]
        if isinstance(rid, str) and l45_files.RULING_ID_RE.fullmatch(rid) and rid not in seen_ids
    ))
    if extra_ids:
        mine.extend(r for _, r in read_rulings(cfg, ruling_ids=extra_ids)
                    if (r.get("written") or {}).get("run") == run["run"])
    cards = [r for r in mine if r["id"] in card_ids and r["state"] == "active"]
    # What the Desk did itself that Dan should see; a card or a pass-up reaches the Manager on its own.
    shown = [r for r in mine if r.get("show_dan") is True and r["outcome"] not in records.CARDS]
    card_notice = deepcopy(run.get("card_notice"))
    if (card_notice or {}).get("state") == "failed":
        card_notice["state"] = send_state(1, card_notice.get("output") or "")
        update_run(path, lambda cur: cur.__setitem__("card_notice", card_notice))
        run["card_notice"] = card_notice
    if (cards or shown) and (not card_notice or card_notice.get("state") == "failed"):
        notice = records.card_notice(run, cards, sum(i.get("outcome") in records.WITHOUT_DAN for i in run["items"]),
                                     shown)
        notice_path = path / "cards.message.txt"
        notice_path.write_text(notice, encoding="utf-8")
        try:
            rc, output = (steer_fn or steer)(manager_argv(run["desk"], notice_path))
            card_notice = {"state": send_state(rc, output), "output": output}
        except Exception as error:
            output = str(error)
            card_notice = {"state": "failed", "output": output}
        if re.search(r"log(?:ged)? only", output, re.I):
            print("The card notice was logged only; cards wait in oc.sh desk cards --open.")
        run, _ = update_run(path, lambda cur: cur.__setitem__("card_notice", card_notice))
    paused = enrolled and not claude_crunch.desk_reports_auto()
    if enrolled and not paused:
        try:
            import oc_usage_wake
            import service_env
            (spawn or oc_usage_wake._SPAWN)(
                ["bash", str(REPO / "scripts/oc.sh"), "desk", "explain"],
                env=service_env.child_environment()[0], cwd=str(REPO), unit_prefix="oc-desk-explain-",
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True)
        except Exception as error:
            # A failed handoff leaves enrollment owed; it must never fail the notice.
            with contextlib.suppress(OSError):
                _explain_log(cfg, f"{run['run']} · not started · {type(error).__name__}: {_explain_error(error)}")
    if paused:
        # The run keeps its `explain` enrollment: the owed reports wait for the switch, none is dropped.
        _explain_log(cfg, f"{run['run']} · automatic report paused · {claude_crunch.SOURCE} desk_reports_auto false · enrolled and owed")
    if getattr(args, "json", False):
        emit(run, args)
    else:
        print(_finish_line(run, cards=len(cards), shown=len(shown), paused=paused))
    return 1 if (run.get("card_notice") or {}).get("state") in ("failed", "uncertain") else 0


def _finish_line(run, *, cards=0, shown=0, paused=False):
    items = len(run.get("items") or [])
    parts = [
        f"{run['run']} finished",
        f"{items} {'item' if items == 1 else 'items'}",
        f"{cards} {'card' if cards == 1 else 'cards'}",
    ]
    if shown:
        parts.append(f"{shown} for Dan")
    if paused:
        parts.append("automatic report paused (enrolled and owed)")
    notice_state = (run.get("card_notice") or {}).get("state")
    if notice_state:
        parts.append(f"notice {notice_state}")
    return " · ".join(parts)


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
#   comment=Recover one Desk report under its existing card lock and stamp automatic writers with kind desk_report and MGR_TOOL.desk_report; preserve readback-before-minting, exact first-input confirmation, durable MemoryWriter report requests, background admission and failed-retry history.,
# ]
class _ExplainCard:
    """One locked visit; stamp automatic writers as background before the report-only locked field merge."""
    def __init__(self, cfg, rid, path, *, again, writer, door, start, dock_pages, socket_sessions, first_input):
        self.cfg, self.rid, self.path, self.again = cfg, rid, path, again
        self.writer, self.door, self.start = writer, door, start
        self.dock_pages, self.socket_sessions, self.first_input = dock_pages, socket_sessions, first_input
        self.last_report, self.report, self.new_writer = None, {}, False

    def result(self, outcome, reason):
        return {"id": self.rid, "result": outcome, "reason": reason, "report": deepcopy(self.last_report)}

    def persist(self, outcome):
        message = commit_message(f"L5 · {self.rid} · report {outcome}", "oc.sh desk explain", "desk explain")
        mw = self.writer or MemoryWriter(self.cfg["nexus_data"], self.cfg["state_dir"])
        req = mw.submit(
            "report",
            f"report:{self.rid}",
            {
                "ruling_id": self.rid,
                "path": self.path,
                "report": deepcopy(self.report),
                "message": message,
            },
        )
        mw.complete(req["id"])
        self.last_report = deepcopy(self.report)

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
                 f"How it reached Dan: {reach}\nFile in nexus-data: {self.path}\n"
                 f"read it whole first; oc.sh desk history --id {self.rid} --json gives the same record.\n"
                 "Write it by HTML REPORT [ap:JMH50D] section 11, A Desk card: the question, not the answer, "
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
            text = Repo(Path(self.cfg["nexus_data"])).show(self.path)
            if text is None:
                raise ValueError("ruling not found: " + self.rid)
            ruling = formats.parse_ruling_file(text)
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
#   comment=Explains explicit ruling ids (ruling_id lookup) or the enrolled owed backlog (globs and parses every DK run.json under desk/runs ever written and spawns Repo.show per item) through the existing report door and writer; serializes each card with an inherited door lock, reconciles pages and sessions, confirms first input, and persists report-only updates via durable MemoryWriter report requests. No cap poller or live Docket dependency. While the crunch file pauses automatic reports (claude_crunch.desk_reports_auto) the bare backlog form waits and marks nothing done; named ids are asked for and go on.,
# ]
def cmd_explain(args, cfg, *, caller_details=None, writer=None, door=None, start=None, dock_pages=None,
                socket_sessions=None, first_input=None) -> int:
    with _open_live_desk(cfg, read_only=True):
        pass
    ids = list(dict.fromkeys(rid.strip().upper() for rid in args.rulings))
    if args.again and not ids:
        raise ValueError("--again requires explicit ruling ids")
    reason = caller_allowed(caller_details=caller_details)
    results = []
    refused = reason is not None
    if not reason and not ids and not claude_crunch.desk_reports_auto():
        # The bare backlog is the automatic path (a Desk finish's detached spawn): paused, it waits. Nothing is marked
        # done and no writer starts, so every enrolled run is still owed when the switch goes; named ids go on below.
        paused = (f"automatic Desk reports are paused ({claude_crunch.SOURCE}: desk_reports_auto false): the enrolled "
                  "runs stay owed until it is removed; name ruling ids (DR-YYYYMMDD-NNN) to write one now")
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
        def one(rid, path):
            lock_path = Path(cfg["state_dir"]) / "desk/explain" / (rid + ".lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            card = _ExplainCard(cfg, rid, path, again=args.again, writer=writer,
                                door=door or explain_door, start=start or explain_start,
                                dock_pages=dock_pages or explain_dock_pages,
                                socket_sessions=socket_sessions or explain_socket_sessions,
                                first_input=first_input or explain_first_input)
            with lock_path.open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return card.visit(lock.fileno())  # Close, never LOCK_UN: a door child may still own this lock.
        if ids:
            for rid in ids:
                if not re.fullmatch(r"DR-\d{8}-\d+", rid):
                    row = {"id": rid, "result": "not started", "reason": "not a ruling id (DR-YYYYMMDD-NNN)", "report": None}
                else:
                    found = read_rulings(cfg, ruling_id=rid)
                    row = one(rid, found[0][0]) if found else {
                        "id": rid, "result": "not started", "reason": "no such ruling", "report": None}
                results.append(row)
        else:
            for run_file in sorted((Path(cfg["state_dir"]) / "desk/runs").glob("DK-*/run.json")):
                run = read_json(run_file)
                enrolled = run.get("explain") or {}
                if not enrolled.get("enrolled_at") or enrolled.get("done_at"):
                    continue
                rows = []
                for item in run["items"]:
                    if not item.get("path"):
                        continue
                    text = Repo(Path(cfg["nexus_data"])).show(item["path"])
                    if text is None:
                        rows.append({"id": item.get("ruling"), "result": "not started", "reason": "no such ruling", "report": None})
                        continue
                    ruling = formats.parse_ruling_file(text)
                    selection = (cfg.get("desk_reports") or {}).get("for") or []
                    if ruling["outcome"] in selection or "show_dan" in selection and ruling.get("show_dan") is True:
                        rows.append(one(ruling["id"], item["path"]))
                results.extend(rows)
                if all(row["result"] in ("started", "already") for row in rows):
                    update_run(run_file.parent, lambda cur: cur.setdefault("explain", {}).__setitem__("done_at", records.iso()))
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
#   comment=Handles desk close, confirm, overrule and wipe: locates its ruling via narrow read_rulings by ruling id (one day folder listed, one file read via cat-file --batch), submits a durable fate request through MemoryWriter whose pure applier merges only state, selected fate key and note at HEAD (updating open-cards.json in the same commit for card outcomes), and emits the merged state and fate (exit 4 queued on wait expiry).,
# ]
def cmd_fate(args, cfg, *, caller_details=None, writer=None, lock_wait_s: float = 900.0):
    """Change only this command's fate fields through a durable fate request."""
    with _open_live_desk(cfg, read_only=True):
        pass
    if reason := caller_allowed(caller_details=caller_details):
        print("REFUSED: " + reason)
        return 1
    if l45_files.RULING_ID_RE.fullmatch(args.ruling):
        found = next(((p, r) for p, r in read_rulings(cfg, ruling_id=args.ruling) if r["id"] == args.ruling), None)
    else:
        found = None
    if found is None:
        raise ValueError("ruling not found: " + args.ruling)
    path, _ = found
    state, key = {"close": ("answered", "answered_by"), "confirm": ("confirmed", "confirmed_by"),
                  "overrule": ("overruled", "overruled_by"), "wipe": ("wiped", "wiped")}[args.command]
    message = commit_message(f"L5 · {args.ruling} · fate {state}", "oc.sh desk " + args.command, "desk fate command")
    fate_value = args.by_turn or records.iso()
    mw = writer or MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    req = mw.submit(
        "fate",
        f"fate:{args.ruling}",
        {
            "ruling_id": args.ruling,
            "path": path,
            "command": args.command,
            "state": state,
            "fate_key": key,
            "fate_value": fate_value,
            "note": args.note,
            "message": message,
        },
    )
    try:
        done = mw.complete(req["id"], wait_s=lock_wait_s)
    except Queued as queued:
        print(f"queued · {queued.identity}")
        return 4
    except RequestFailed as failed:
        raise ValueError(failed.error) from None
    result = done.get("result")
    if not isinstance(result, dict):
        # Fallback if a previously committed request was adopted via ancestry lookup.
        reloaded = next((r for _, r in read_rulings(cfg, ruling_id=args.ruling) if r["id"] == args.ruling), None)
        result = {"ruling": args.ruling, "state": reloaded["state"], "fate": reloaded["fate"]} if reloaded else {
            "ruling": args.ruling, "state": state, "fate": {key: fate_value, "note": args.note}
        }
    emit(result, args)
    return 0


# @beacon[
#   id=opc-memory@cmd_resolve_delivery,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Operator resolution for an imported ambiguity in the live Desk database (manager or terminal callers only, checked inside the live gate): delegates to Desk.resolve_legacy_delivery with --reconcile (query-only exact-id check), --confirm or --supersede and an optional note.,
# ]
def cmd_resolve_delivery(args, cfg, *, caller_details=None, look_fn=None, standing_fn=None, desk=None):
    """Operator resolution of an imported ambiguous delivery (--reconcile, --confirm or --supersede)."""
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        if reason := caller_allowed(caller_details=caller_details, categories=("manager", "terminal")):
            print("REFUSED: " + reason)
            return 1
        action = "reconcile" if args.reconcile else "confirm" if args.confirm else "supersede"
        res = d.resolve_legacy_delivery(
            args.delivery_key, action=action, note=getattr(args, "note", None),
            look_fn=look_fn, standing_fn=standing_fn,
        )
        emit(res, args)
        return 0


# @beacon[
#   id=opc-memory@cmd_deliver,
#   slice_labels=opc-memory,opc-desk-delivery,opc-desk-rulings,
#   kind=ast,
#   comment=Blocker B2's `oc.sh desk deliver <delivery_key>`, entered only through the exact live protocol gate: a missing, imported, terminal or superseded delivery is a quiet noop; a live claim is left alone; pending or failed work is delivered, a dead standing claim recovered and dispatched or uncertain work reconciled query-only, all through DeliverySeam.,
# ]
def cmd_deliver(args, cfg, *, desk=None, seats=None, steer_fn=None, look_fn=None, standing_fn=None) -> int:
    """Advance one Desk delivery exactly by its durable state, never sending twice."""
    key = args.delivery_key
    with _open_live_desk(cfg, read_only=False, desk=desk) as d:
        with d.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM desk_deliveries WHERE delivery_key=?", (key,))
            row = dict(rows[0]) if rows else None
        if (row is None or row["legacy_imported"] == 1
                or row["state"] in ("delivered", "logged", "queued", "superseded", "resolved_legacy")):
            emit({"delivery_key": key, "state": row["state"] if row else "absent", "noop": True}, args)
            return 0
        seam = DeliverySeam(d, seats=seats, steer_fn=steer_fn, look_fn=look_fn, standing_fn=standing_fn)
        if row["state"] in ("pending", "failed"):
            outcome = seam.deliver(key)
        elif row["state"] == "claimed":
            if process_alive(row["claim_pid"], row["claim_start_ticks"]) is True:
                emit({"delivery_key": key, "state": "claimed", "noop": True, "detail": "claim still alive"}, args)
                return 0
            if row["route_kind"] == "standing_role":
                outcome = seam.recover_standing_claim(key)
            else:
                outcome = seam.deliver(key)
        elif row["state"] in ("dispatched", "uncertain"):
            outcome = seam.reconcile(key)
        else:
            outcome = seam.reconcile(key)
        emit({"delivery_key": key, "state": outcome.state, "detail": outcome.detail, "noop": False}, args)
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
#   comment=Builds Grill Me proxy opening context from horizon.md, last-24h L1 turns (index + live), and the program CARD.md located by scanning the full nexus-data index with git ls-files across programs and quick folders.,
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
    cards = git(cfg["nexus_data"], "ls-files", "--", f"programs/**/*--{core}--*/CARD.md",
                f"quick/**/*--{core}--*/CARD.md").splitlines() if core else []
    lines += ["# Program card", git(cfg["nexus_data"], "show", "HEAD:" + cards[0]) if cards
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


# @beacon[
#   id=opc-memory@desk_ask_proxy,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Start or follow up the run's Grill Me proxy through the existing memory launcher and backend-neutral steer and seat wait owners; collect without resending then verify the final YAML against refs and the round bar before returning the checked view.,
# ]
def cmd_ask_proxy(args, cfg, *, caller_details=None, start_seat=None, follow_up=None, wait=None,
                  db=None, live_turns=None):
    with _open_live_desk(cfg, read_only=True):
        pass
    if reason := caller_allowed(args.run, caller_details=caller_details):
        print("REFUSED: " + reason)
        return 1
    path, run = read_run(cfg, args.run)
    if args.collect:
        if not run.get("proxy_round"):
            raise ValueError("no proxy round to collect")
        round_ = read_json(path / "rounds" / "pending.json")
    else:
        round_ = validate_round(formats._load(Path(args.round_file).read_text(encoding="utf-8")))
        text = formats._dump(round_)
        (path / "rounds" / f"round-{round_['round']}.yaml").write_text(text, encoding="utf-8")
        run["proxy_round"] = round_["round"]
        write_json(path / "rounds/pending.json", round_)
    index = db if db is not None else store.open_index(cfg=cfg)
    try:
        import oc_claude
        try:
            if not args.collect:
                if not run.get("proxy_session"):
                    proxy_path = path / "proxy"
                    proxy_path.mkdir(exist_ok=True)
                    first = proxy_context(cfg, index, round_, live_turns=live_turns)
                    with contextlib.redirect_stdout(io.StringIO()):
                        receipt = (start_seat or seats.start_seat)("proxy", proxy_path, first,
                            **cfg["seats"]["proxy"], extra_labels={"run": run["run"], "desk": run["desk"]})
                    run["proxy_session"] = receipt["execution_id"]
                else:
                    with contextlib.redirect_stdout(io.StringIO()):
                        if follow_up:
                            follow_up(run["proxy_session"], formats._dump(round_))
                        else:
                            import oc_steer
                            argv = ["--sid", run["proxy_session"], "--asks", "--force", "--no-reminder",
                                    "--file", str(path / "rounds" / f"round-{round_['round']}.yaml")]
                            code = asyncio.run(oc_steer.run(oc_steer.build_parser().parse_args(argv)))
                            if code:
                                raise oc_claude.SeatError(f"Proxy follow-up returned {code}.")
                update_run(path, lambda cur: cur.update(proxy_session=run["proxy_session"],
                                                        proxy_round=run.get("proxy_round")))
            buf = []
            if wait:
                rc = wait(run["proxy_session"], max_s=args.max, result_text=buf, out=lambda *_: None)
            else:
                import oc_seat
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = oc_seat.wait_any(run["proxy_session"], max_s=args.max, result_text=buf)
        except oc_claude.SeatError as error:
            update_run(path, lambda cur: cur.update(state="failed", why=str(error)))
            print("Proxy could not start or continue: " + str(error))
            return 3
        if rc:
            print(f"Proxy wait returned {rc}.")
            if rc == 2:
                print(f"oc.sh desk ask-proxy --run {run['run']} --collect")
                return 2
            return 1
        view, answers = proxy_answers("\n\n".join(buf), round_, index, fresh_days=cfg.get("fresh_days", 30))
        base = path / "rounds" / f"round-{round_['round']}"
        base.with_suffix(".answers.txt").write_text(view + "\n", encoding="utf-8")
        update_run(path, lambda cur: cur.__setitem__("proxy_round_completed", round_["round"]))
        if args.json:
            emit({"round": round_["round"], "answers": answers, "view": view}, args)
        else:
            print(view)
        return 0
    finally:
        if db is None:
            index.close()


def cmd_import_legacy(args, cfg, *, caller_details=None):
    """Additive offline importer, optionally carrying Step 4 Manager transition witnesses keyed by session ID."""
    from dataclasses import asdict
    from engine.desk.migrate import import_from_path
    refused = caller_allowed(caller_details=caller_details, categories=("manager", "terminal"))
    if refused:
        print("REFUSED: " + refused, file=sys.stderr)
        return 1
    # The engine owns connection acquisition; the importer retains its precondition and schema timing.
    if getattr(args, "manager_transitions_file", None):
        transitions = read_json(args.manager_transitions_file)
        if not isinstance(transitions, dict):
            raise ValueError("Manager transitions must be a JSON mapping keyed by session ID")
        cfg = {**cfg, "desk_manager_transitions": transitions}
    result = import_from_path(cfg, flip=args.flip, dry_run=args.dry_run)
    emit(asdict(result), args)
    return 0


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
    rule.add_argument("--dry-run", action="store_true")
    proxy = commands.add_parser("ask-proxy")
    proxy.add_argument("--run", required=True)
    round_source = proxy.add_mutually_exclusive_group(required=True)
    round_source.add_argument("--round-file")
    round_source.add_argument("--collect", action="store_true")
    proxy.add_argument("--max", type=float, default=540)
    finish = commands.add_parser("finish")
    finish.add_argument("--run", required=True)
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
    resolve = commands.add_parser("resolve-delivery")
    resolve.add_argument("delivery_key")
    resolve_how = resolve.add_mutually_exclusive_group(required=True)
    resolve_how.add_argument("--reconcile", action="store_true",
                             help="query the bound native message only; no resend")
    resolve_how.add_argument("--confirm", action="store_true",
                             help="record the imported delivery as delivered")
    resolve_how.add_argument("--supersede", action="store_true",
                             help="record the imported delivery as superseded")
    prose_flag(resolve, "--note")
    deliver = commands.add_parser("deliver")
    deliver.add_argument("delivery_key")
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
#   comment=Dispatches unchanged live Desk handlers plus offline import-legacy with optional input-bound Step 4 Manager transition witnesses and protocol-gated sweep. Dry-run import reports writer exclusions without self-blocking. Keeps existing exits and maps CutoverNotLive to 75 and CutoverBlocked to 1; no repair scan or nexus-data lock precedes a command's own work.,
# ]
def main(argv=None):
    from engine.desk import CutoverNotLive, CutoverBlocked
    args = build_parser().parse_args(argv)
    try:
        cfg = config.load()
        fn = {"run": cmd_run, "status": cmd_status, "rule": cmd_rule, "ask-proxy": cmd_ask_proxy,
              "finish": cmd_finish, "cards": cmd_cards, "settled": cmd_settled, "history": cmd_history,
              "conversation": cmd_conversation, "mode": cmd_mode, "explain": cmd_explain,
              "resolve-delivery": cmd_resolve_delivery, "deliver": cmd_deliver,
              "import-legacy": cmd_import_legacy, "sweep": cmd_sweep}.get(
                  args.command, cmd_fate)
        return fn(args, cfg)
    except CutoverNotLive as error:
        print("NOT LIVE: " + str(error), file=sys.stderr)
        return 75
    except CutoverBlocked as error:
        print("BLOCKED: " + str(error), file=sys.stderr)
        return 1
    except Queued as queued:
        print(f"queued · {queued.identity}")
        return 4
    except RequestFailed as failed:
        if failed.withdrawn:
            print("REFUSED: offer withdrawn; this Desk run no longer owns its batch")
        else:
            print("FAILED: " + failed.error, file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, yaml.YAMLError, FileNotFoundError) as error:
        print("BAD INPUT: " + str(error), file=sys.stderr)
        return 2
    except Exception as error:
        print("FAILED: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
