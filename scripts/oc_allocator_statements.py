"""The allocator's statement reader and correction writer (the slow path).

Use ``oc.sh allocator_statements read | settings | pin | never | hold | set | publish``.
``publish --file PATH`` publishes a cockpit note (``-`` reads stdin), so a $ or backtick in it stays literal.
``engine.sqlite3`` is the one authority: ``read`` composes ``allocator-statements/1`` from the typed queue, its
holds, the global ladders and the loop state, and every correction commits SQLite behind ``engine.alloc.Allocator``
first and publishes the one-way ladder or queue mirror strictly after that commit. A program's own notes are still
read here, because its cast, demand and registry history live on its root.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import yaml
from yaml.nodes import MappingNode, SequenceNode
from yaml.tokens import FlowEntryToken
from yaml.events import AliasEvent, MappingStartEvent, MappingEndEvent, SequenceStartEvent, SequenceEndEvent, ScalarEvent
import oc_registry

from oc_common import Workflowy, extract_yaml_block, read_text_source
from oc_allocator_compile import LANGUAGE, SeatCatalog, care_value, _jsonable
from oc_allocator import AGENTS_DIR, READ_TIMEOUT, _launch


def _atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _settings(settings=None):
    """The caller's own handles (a test's injection); the typed engine needs no state file."""
    return settings if isinstance(settings, dict) else {}


def _items(answer) -> list[dict]:
    """One Room answer's rows; refuses loudly on any Room error envelope."""
    if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
        raise RuntimeError(f"allocator Room read failed: {_answer_error(answer)}")
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    rows = data.get("items") or answer.get("items") or []
    return [row for row in rows if isinstance(row, dict)]


def _answer_error(answer) -> str:
    """The one line a failed Room answer carries."""
    error = answer.get("error") if isinstance(answer, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "unknown coverage")
    return str(error) if error else "unknown coverage"


# @beacon[
#   id=oc-allocator-statements@settings,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reports the two handles the typed allocator makes unnecessary (engine.sqlite3 is the ladder and queue authority) and returns exactly the handles Dan supplied, including a cockpit node; it writes no state file and calls no Workflowy.,
# ]
def settings(ladders, queue, cockpit_node=None):
    """No settings file: engine.sqlite3 is the ladder and queue authority, and the cockpit node is Dan's own word."""
    result = {"ladders": ladders, "queue": queue}
    if cockpit_node is not None:
        result["cockpit_node"] = cockpit_node
    print("allocator_statements: engine.sqlite3 is the ladder and queue authority; a cockpit node is named with "
          "--cockpit-node or OC_ALLOCATOR_COCKPIT_NODE when publishing.", file=sys.stderr)
    return result


def _required(note, key, where):
    block = extract_yaml_block(note, key)
    if block is None:
        raise ValueError(f"{where}: no readable {key} block")
    return block


def _tenure_row(item: dict) -> dict:
    """One tenure in the shape the registry-shaped readers consume: Room's projection plus report, execution and
    the legacy opencode_session_id an older reader matches an OpenCode base session by."""
    row = dict(item)
    row["report"] = item.get("report_ap")
    session = item.get("session")
    row["execution"] = {"backend": item.get("backend"), "id": session,
                        "model": item.get("model"), "variant": item.get("variant")}
    row["opencode_session_id"] = session if str(session or "").lower().startswith("ses_") else None
    return row


def _room_tenures(program: str) -> list[dict]:
    """Every tenure of one program, newest first, drained fail-closed through oc_common.all_tenures."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        return [_tenure_row(item) for item in all_tenures(room, program, index_only=True)]
    finally:
        room.store.close()


# @beacon[
#   id=oc-allocator-statements@program,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads each program root's live Workflowy note via wf.read_note(root) (extracting title plus an unused program_interface YAML block), Room.tenures (index_only=True, newest first) and Room.policy(root) (kind, cast/worker, demand, conductor_model); if no tenure recorded a Conductor model, falls back to the last Conductor row in the awaited running observation (from oc.sh view --running --json, whose errors _run swallows into {}).,
# ]
async def _program(wf, root, running=None):
    """Read cast, demand and the program's tenures; keep model precedence.

    Demand is carried verbatim, including unreadable values, for the compiler.
    No section adds no key. The living program_interface supplies only its
    existing seed pointer and sessions, never a demand home. History is
    Room.tenures, and the observed running row is the only other source of the
    Conductor model. An awaitable running observation is joined only after the
    note and tenure reads finish.
    """
    title, note = await wf.read_note(root)
    interface = (extract_yaml_block(note, "program_interface") or {}).get("program_interface") or {}
    sessions = _room_tenures(root)
    from engine.room import Room

    def read_policy():
        room = Room.open()
        try:
            return room.policy(root)
        finally:
            room.store.close()
    pol_ans = await asyncio.to_thread(read_policy)
    pdata = (pol_ans.get("data") or {}) if isinstance(pol_ans, dict) else {}
    policy = pdata.get("policy") if isinstance(pdata.get("policy"), dict) else {}
    is_quick = pdata.get("kind") == "quick"
    result = {"title": title, "policy": policy, "policy_present": bool(policy), "cast": [],
              "conductor_model": policy.get("conductor_model")}
    if is_quick:
        worker = policy.get("worker")
        if worker:
            result["cast"].append({"role": "quick worker", **(worker if isinstance(worker, dict) else {"agent": worker})})
    else:
        result["cast"] = policy.get("cast") or []
    for session in sessions:
        model = session.get("model") or (session.get("execution") or {}).get("model")
        variant = session.get("variant") or (session.get("execution") or {}).get("variant")
        if model:
            result["conductor_model"] = model
            if variant:
                result["conductor_model"] += f"#{variant}"
            break
    if asyncio.isfuture(running) or asyncio.iscoroutine(running):
        running = await running
    current = [row for row in (running or {}).get("sessions", [])
               if row.get("program") == root and str(row.get("role", "")).casefold() == "conductor"]
    if current and not result["conductor_model"]:
        model = current[-1].get("model")
        if isinstance(model, dict):
            provider = model.get("providerID")
            identifier = model.get("id") or model.get("modelID")
            variant = model.get("variant")
            readable = all(isinstance(value, str) and value.strip() and value not in ("?", "None", "unknown")
                           for value in (provider, identifier))
            model = f"{provider}/{identifier}" if readable else None
            if model and variant:
                model += f"#{variant}"
        result["conductor_model"] = model
    result["running_sessions"] = [row for row in (running or {}).get("sessions", []) if row.get("program") == root]
    if result["conductor_model"] or current:
        # Preserve the observed role even when its identity cannot be compared.
        result["cast"].append({"role": "Conductor", "model": result["conductor_model"]})
    return result


def _ladder_block(raw: dict, resolved: dict, loop: dict) -> dict:
    """One seat-ladders/1 block from the typed rows: every enabled global ladder with its ordered tiers, the
    caller-scoped roles map (None when unrecorded), the open cash routes and the standing OpenRouter budget."""
    for ans in (resolved, loop):
        if not isinstance(ans, dict) or ans.get("error") or ans.get("ok") is False:
            raise RuntimeError(f"allocator Room read failed: {_answer_error(ans)}")
    seat_ladders: dict[str, dict] = {}
    for row in _items(raw):
        if row.get("scope_kind") != "global" or not row.get("enabled"):
            continue
        name = row.get("ladder_name") or row.get("ladder_id")
        tiers = {tier: [] for tier in ("preferred", "acceptable", "last_resort")}
        for rung in row.get("rungs") or ():
            tier = rung.get("tier")
            if tier in tiers and isinstance(rung.get("agent"), str) and rung["agent"].strip():
                tiers[tier].append(rung["agent"].strip())
        seat_ladders[str(name)] = tiers
    data = resolved.get("data") if isinstance(resolved.get("data"), dict) else {}
    if "roles" not in data or data["roles"] is None:
        roles = None
    elif not isinstance(data["roles"], dict):
        raise ValueError("roles must be a mapping")
    else:
        roles = dict(data["roles"])
    block = {"seat_ladders": seat_ladders, "roles": roles,
             "rules": {"cash_routes": list(data.get("cash_routes") or ())}}
    look = loop.get("data", {}).get("look") if isinstance(loop.get("data"), dict) else None
    if isinstance(look, dict) and look.get("openrouter_dollars_a_day") is not None:
        block["pools"] = {"openrouter_dollars_a_day": look["openrouter_dollars_a_day"]}
    return block


def _queue_entries(queue_answer: dict, holds_answer: dict) -> list[dict]:
    """The typed queue rows in the statements shape, each with its one active hold and its typed cap."""
    active = {row.get("program") or row.get("queue_key"): row for row in _items(holds_answer)}
    entries = []
    for row in _items(queue_answer):
        hold = active.get(row.get("program")) or active.get(row.get("queue_key")) or {}
        entry = {"program": row.get("program"), "key": row.get("queue_key"), "words": row.get("words"),
                 "class": row.get("class"), "care": row.get("care"), "hold": bool(hold),
                 "unlined": None if row.get("unlined") is None else bool(row["unlined"]),
                 "start": row.get("start_cmd"), "note": row.get("note")}
        kind, value = row.get("cap_kind"), row.get("cap_value")
        if kind is not None and value is not None:
            entry["bucket"] = {"cap": {"kind": kind, "value": float(value),
                                       "unit": row.get("cap_unit")}}
        entries.append(entry)
    return entries


def require_cap_unit(cap) -> str:
    """Return the recorded cap unit string, or refuse by name when unrecorded."""
    unit = (cap["unit"] if "unit" in cap else cap.get("cap_unit")) if isinstance(cap, dict) else cap
    if not isinstance(unit, str) or not unit.strip():
        raise ValueError("cap_unit is not recorded")
    return unit.strip()


# @beacon[
#   id=oc-allocator-statements@read,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Composes allocator-statements/1 from five Room reads of engine.sqlite3 (queue, active holds, raw/resolved global ladders, loop state) plus per-root _program (which calls live Workflowy wf.read_note(root), Room.tenures, Room.policy and falls back to oc.sh view --running --json for conductor_model); raises on a failed Room read and writes disk only when --out is given.,
# ]
async def read(wf, configured=None, *, now=None, out=None, running=None):
    """§6.5.1 from the typed engine, with no last-good side file and no page grammar.

    ``wf`` is injected for tests; the command alone opens the shared client, and only a program root's own
    cast, demand and registry history are read from it. A declared StageConfiguration handle is read directly,
    never found by title. Extra YAML scalar types are recorded as JSON data rather than rejected. Unreadable
    demand never fails a read.
    """
    configured = _settings(configured)
    from engine.room import Room
    room = Room.open()
    try:
        queue_answer = room.allocator_queue()
        holds_answer = room.allocator_holds(active_only=True)
        raw_ladders = room.allocator_ladders(overlay_scope=None, resolved=False)
        resolved = room.allocator_ladders(overlay_scope=None, resolved=True)
        loop = room.allocator_loop_state()
    finally:
        room.store.close()
    for answer in (queue_answer, holds_answer, raw_ladders, resolved, loop):
        if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
            raise RuntimeError(f"the typed allocator is unreadable: {_answer_error(answer)}")
    entries = _queue_entries(queue_answer, holds_answer)
    programs = {}
    for entry in entries:
        root = entry.get("program")
        if root and root not in programs:
            programs[root] = await _program(wf, root, running)
    result = _jsonable({
        "schema": "allocator-statements/1", "read_at": time.time() if now is None else now,
        "ladders": {"handle": "engine.sqlite3", "block": _ladder_block(raw_ladders, resolved, loop)},
        "queue": {"handle": configured.get("queue") or "engine.sqlite3", "entries": entries},
        "programs": programs, "errors": [],
    })
    if out is not None:
        _atomic_json(out, result)
    return result


async def _mirror_queue(wf) -> None:
    """Publish the committed queue page after the write; a mirror failure never rolls SQLite back."""
    if wf is None:
        return
    from engine.alloc.render import sync_queue_mirror
    from engine.store import Store
    store = None
    try:
        store = Store.reader()
        await sync_queue_mirror(store, wf)
    except Exception as error:  # noqa: BLE001 - a mirror failure is said, never a rollback
        print(f"⚠️ allocator_statements: the queue page was not mirrored: {' '.join(str(error).split())[:200]}",
              file=sys.stderr)
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001 - an already-closed reader closes nothing
                pass


async def _mirror_ladders(wf) -> None:
    """Publish the committed ladders page after the write; a mirror failure never rolls SQLite back."""
    if wf is None:
        return
    from engine.alloc.render import sync_ladders_mirror
    from engine.store import Store
    store = None
    try:
        store = Store.reader()
        await sync_ladders_mirror(store, wf)
    except Exception as error:  # noqa: BLE001 - a mirror failure is said, never a rollback
        print(f"⚠️ allocator_statements: the ladders page was not mirrored: {' '.join(str(error).split())[:200]}",
              file=sys.stderr)
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001 - an already-closed reader closes nothing
                pass


async def _write_queue(wf, program, updates: dict):
    """One version-CAS queue-row write, then the queue mirror; → whether anything changed."""
    from engine.alloc import Allocator, canonical_program
    from engine.room import Room
    from engine.store import Store
    prog = canonical_program(program)
    store = Store.open()
    try:
        writer = Allocator(store)
        room = Room.over(store)
        row = next(iter(_items(room.allocator_queue(program=prog, include_removed=True))), None)
        if row is None:
            raise ValueError(f"{prog}: no allocator queue entry; add it with `oc.sh allocator_queue add {prog}`")
        if all(row.get(key) == value for key, value in updates.items()):
            return False
        writer.set_queue_entry(queue_key=row["queue_key"], row=updates, expected_version=row["version"],
                               updated_by="allocator_statements")
    finally:
        store.close()
    await _mirror_queue(wf)
    return True


# @beacon[
#   id=oc-allocator-statements@pin,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Pins one program's ladder by writing the typed program-scoped alloc_ladders row's pinned column (0 when off) through Allocator.set_ladder or create_ladder with its version witness, then publishes the one-way ladders mirror after the commit; no note bytes are touched and off on an absent row changes nothing.,
# ]
async def pin(wf, program, ladder, *, off=False):
    from engine.alloc import Allocator, canonical_program
    from engine.room import Room
    from engine.store import Store
    prog = canonical_program(program)
    ladder_id = f"program:{prog}:{ladder}"
    pinned = 0 if off else 1
    store = Store.open()
    try:
        writer = Allocator(store)
        room = Room.over(store)
        found = next((row for row in _items(room.allocator_ladders(program=prog, resolved=False))
                      if row.get("ladder_id") == ladder_id), None)
        if found is not None:
            if int(found.get("pinned") or 0) == pinned:
                return False
            writer.set_ladder(ladder_id=ladder_id, row={"pinned": pinned}, expected_version=found["version"],
                              updated_by="allocator_statements")
        elif off:
            return False
        else:
            writer.create_ladder(row={"ladder_id": ladder_id, "scope_kind": "program", "scope_key": prog,
                                      "ladder_name": ladder, "roles_json": [], "pinned": pinned,
                                      "no_chinese": 0, "enabled": 1, "source": "dan",
                                      "updated_by": "allocator_statements"}, rungs=())
    finally:
        store.close()
    await _mirror_ladders(wf)
    return True


# @beacon[
#   id=oc-allocator-statements@hold,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Changes or removes only one program's typed alloc_queue lines_fixed value through Allocator.set_queue_entry with its version witness and publishes the one-way queue mirror after the commit; every other column and every hold is untouched.,
# ]
async def hold(wf, program, lines):
    value = None if str(lines) == "off" else int(lines)
    return await _write_queue(wf, program, {"lines_fixed": value})


# @beacon[
#   id=oc-allocator-statements@set,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Changes only one program's typed alloc_queue class or care column through Allocator.set_queue_entry with its version witness, using the declared vocabulary to refuse 'ordinary' and invalid class/care values loudly, then publishes the one-way queue mirror after the commit.,
# ]
async def set(wf, program, key, value):
    if key == "care":
        if value is None or isinstance(value, bool):
            raise ValueError("care: use strict, careful, flexible, open, or an importance from 1 to 10")
        if isinstance(value, str):
            text = value.strip().lower()
            if not text:
                raise ValueError("care: use strict, careful, flexible, open, or an importance from 1 to 10")
            value = int(text) if text.isascii() and text.isdecimal() else text
        care, _ = care_value(value)
        return await _write_queue(wf, program, {"care": care})
    if key == "class":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        klass = value.strip().lower()
        if klass not in LANGUAGE["classes"]:
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        return await _write_queue(wf, program, {"class": klass})
    raise ValueError("set: choose class or care")


def _named_seat(rung: dict, targets: set[str], catalog) -> bool:
    """Whether one rung's seat, its quick twin or any route it names is one of the targets."""
    agent = str(rung.get("agent") or "").strip()
    if not agent:
        return False
    if agent in targets or agent.removeprefix("quick-") in targets:
        return True
    return bool({route["seat"] for route in catalog.resolve(agent)} & targets)


# @beacon[
#   id=oc-allocator-statements@never,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Removes a named seat from exactly the typed global ladders the requested page group or role names, matching the seat, its quick twin and every route SeatCatalog resolves for it, rewriting only those ladders' rungs through Allocator.set_ladder_rungs with their version witness and publishing the one-way ladders mirror after the commit.,
# ]
async def never(wf, seat, target, configured=None, *, agents_dir=AGENTS_DIR):
    from engine.alloc import Allocator
    from engine.room import Room
    from engine.store import Store
    catalog = SeatCatalog(agents_dir)
    targets = {seat, *(route["seat"] for route in catalog.resolve(seat))}
    changed = False
    store = Store.open()
    try:
        writer = Allocator(store)
        room = Room.over(store)
        for row in _items(room.allocator_ladders(resolved=False)):
            if row.get("scope_kind") != "global":
                continue
            named = [str(row.get("ladder_name") or row.get("ladder_id"))]
            named += [str(role) for role in row.get("roles") or ()]
            if target not in named:
                continue
            rungs = [dict(rung) for rung in row.get("rungs") or ()]
            kept = [rung for rung in rungs if not _named_seat(rung, targets, catalog)]
            if len(kept) == len(rungs):
                continue
            writer.set_ladder_rungs(ladder_id=row["ladder_id"], rungs=kept, expected_version=row["version"],
                                    updated_by="allocator_statements")
            changed = True
    finally:
        store.close()
    if changed:
        await _mirror_ladders(wf)
    return changed


def _acknowledged(answer, handle):
    metadata = json.loads(answer) if isinstance(answer, str) else answer
    if isinstance(metadata, dict) and (metadata.get("success") is False or metadata.get("error")
                                       or metadata.get("edits_applied") == 0):
        raise RuntimeError(f"{handle}: write was not applied: {answer}")


# @beacon[
#   id=oc-allocator-statements@publish,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Publishes the supplied cockpit note (a file or - for stdin) in one note edit to the cockpit node the caller or OC_ALLOCATOR_COCKPIT_NODE names; it reads no settings file and refuses before opening a client when no cockpit node is set.,
# ]
async def publish(wf, file, configured=None):
    configured = _settings(configured)
    handle = configured.get("cockpit_node") or os.environ.get("OC_ALLOCATOR_COCKPIT_NODE")
    if not handle:
        raise ValueError("Allocator settings are missing cockpit_node; name it with --cockpit-node or "
                         "OC_ALLOCATOR_COCKPIT_NODE.")
    text = read_text_source(file, strip=False, allow_empty=True)
    await wf.read_note(handle)
    answer = await wf.call("node", "edit", {"node_handle": handle, "note": text, "diff": "none"})
    _acknowledged(answer, handle)
    return handle


async def _run(args):
    """Run one command; overlap the fresh running read with the note I/O the program roots still need."""
    if args.verb == "settings":
        settings(args.ladders, args.queue, args.cockpit_node)
        return 0
    if args.verb == "publish":
        configured = _settings()
        if args.cockpit_node:
            configured = {**configured, "cockpit_node": args.cockpit_node}
        if not (configured.get("cockpit_node") or os.environ.get("OC_ALLOCATOR_COCKPIT_NODE")):
            raise ValueError("Allocator settings are missing cockpit_node; name it with --cockpit-node or "
                             "OC_ALLOCATOR_COCKPIT_NODE.")
    async with Workflowy() as wf:
        if args.verb == "publish":
            handle = await publish(wf, args.file, configured if args.cockpit_node else None)
            print(f"Cockpit published to {handle}.")
            return 0
        if args.verb == "read":
            async def observe_running():
                try:
                    return await asyncio.to_thread(_launch, ["view", "--running", "--json"], READ_TIMEOUT)
                except (ValueError, RuntimeError):
                    return {}
            running = asyncio.create_task(observe_running())
            result = await read(wf, out=args.out, running=running)
            await running
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if args.verb == "pin":
            changed = await pin(wf, args.program, args.ladder, off=args.off == "off")
        elif args.verb == "hold":
            changed = await hold(wf, args.program, args.lines)
        elif args.verb == "never":
            changed = await never(wf, args.seat, args.target)
        else:
            changed = await set(wf, args.program, args.key, args.value)
        words = " ".join(str(getattr(args, k)) for k in ("program", "ladder", "off", "seat", "target", "key", "value", "lines")
                         if getattr(args, k, None) is not None)
        print(f"{args.verb} {words}: {'changed' if changed else 'already as requested'}.")
        return 0


# @beacon[
#   id=oc-allocator-statements@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=The slow-path statements command dispatches the typed read of engine.sqlite3, the four exact-key corrections (each a version-CAS write plus its one-way mirror) and cockpit publication through the existing Workflowy client. Publication's file or stdin uses the shared literal reader and its cockpit node comes from --cockpit-node or OC_ALLOCATOR_COCKPIT_NODE; all verbs answer help without opening a client.,
# ]
def main(argv=None):
    """Dispatch the slow-path statement commands through the one shared client."""
    parser = argparse.ArgumentParser(prog="oc.sh allocator_statements", description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    read_parser = verbs.add_parser("read", help="read the typed statements and optionally save them")
    read_parser.add_argument("--out")
    settings_parser = verbs.add_parser("settings", help="report the handles the typed engine replaces")
    settings_parser.add_argument("--ladders", required=True)
    settings_parser.add_argument("--queue", required=True)
    settings_parser.add_argument("--cockpit-node")
    pin_parser = verbs.add_parser("pin", help="keep this ladder or role on its cast")
    pin_parser.add_argument("program")
    pin_parser.add_argument("ladder")
    pin_parser.add_argument("off", nargs="?", choices=["off"])
    hold_parser = verbs.add_parser("hold", help="fix a program's lines, or remove its hold")
    hold_parser.add_argument("program")
    hold_parser.add_argument("lines", help="a whole line count, or off")
    never_parser = verbs.add_parser("never", help="remove a seat from a page ladder, group, or role")
    never_parser.add_argument("seat")
    never_parser.add_argument("target")
    set_parser = verbs.add_parser("set", help="change a program's class or care")
    set_parser.add_argument("program")
    set_parser.add_argument("key", choices=["class", "care"])
    set_parser.add_argument("value")
    publish_parser = verbs.add_parser("publish", help="publish a cockpit file to the configured cockpit node")
    publish_parser.add_argument("--file", required=True, help="the cockpit note: a UTF-8 file, or - for stdin")
    publish_parser.add_argument("--cockpit-node", help="the cockpit node handle, when Dan names it here")
    try:
        args = parser.parse_args(argv)
        return asyncio.run(_run(args))
    except SystemExit as exc:
        return 0 if exc.code is None else (int(exc.code) if isinstance(exc.code, int) else 1)
    except Exception as error:
        if type(error).__name__ == "ConductorRetiredError":
            print(str(error), file=sys.stderr)
            return 5
        print(f"allocator_statements: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
