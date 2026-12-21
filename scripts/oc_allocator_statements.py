"""The allocator's statement reader and correction writer (the slow path).

Use ``oc.sh allocator_statements read | settings | pin | never | hold | set | publish``.
``publish --file PATH`` publishes a cockpit note (``-`` reads stdin), so a $ or backtick in it stays literal.
``engine.sqlite3`` is the one authority: ``read`` composes ``allocator-statements/1`` strictly from Room
(the typed queue, active holds, global ladders, and per-program Room program/seat/session facts), and every
correction commits SQLite behind ``engine.alloc.Allocator`` first and publishes the one-way ladder or queue
mirror strictly after that commit.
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

from oc_allocator_compile import LANGUAGE, SeatCatalog, care_value, read_text_source, _jsonable

Workflowy = None


def _workflowy_cls():
    if Workflowy is not None:
        return Workflowy
    from oc_common import Workflowy as _cls
    return _cls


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
    print("allocator_statements: engine.sqlite3 is the ladder and queue authority; name the cockpit node with "
          "--cockpit-node when publishing.", file=sys.stderr)
    return result


def _error_code(answer) -> str | None:
    if not isinstance(answer, dict):
        return None
    error = answer.get("error")
    if isinstance(error, dict) and error.get("code"):
        return str(error["code"])
    code = answer.get("code")
    return str(code) if code else None


# @beacon[
#   id=oc-allocator-statements@program,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads one program strictly from Room (Room.program, Room.seat('program:<root>'), and Room.session(holder, live=False)) with zero Workflowy or running-session reads; projects conductor_model from Room.session.model (or 'not known') alongside conductor_request (requested_model, requested_ladder, requested_rung) labelled as our act's request, refusing loudly on unexpected Room errors.,
# ]
def _program(root: str, *, room=None) -> dict:
    """Read one program's Room row, held program seat, and Conductor session facts."""
    owned = room is None
    if owned:
        from engine.room import Room
        room = Room.open()
    try:
        prog_ans = room.program(root, live=False)
        if not isinstance(prog_ans, dict):
            raise RuntimeError(f"allocator Room read failed: {_answer_error(prog_ans)}")
        program_found = True
        prog_data: dict = {}
        if prog_ans.get("error") or prog_ans.get("ok") is False:
            if _error_code(prog_ans) == "not_found":
                program_found = False
            else:
                raise RuntimeError(f"allocator Room read failed: {_answer_error(prog_ans)}")
        elif isinstance(prog_ans.get("data"), dict):
            prog_data = prog_ans["data"]

        seat_ans = room.seat(f"program:{root}")
        if not isinstance(seat_ans, dict) or seat_ans.get("error") or seat_ans.get("ok") is False:
            raise RuntimeError(f"allocator Room read failed: {_answer_error(seat_ans)}")
        seat_data = seat_ans.get("data") if isinstance(seat_ans.get("data"), dict) else {}
        seat_status = seat_data.get("status")
        if seat_status not in ("held", "no_holder"):
            raise RuntimeError(f"allocator Room read failed: unexpected seat status {seat_status!r} for program:{root}")

        holder = seat_data.get("holder") if seat_status == "held" else None
        conductor_session = None
        conductor_model = "not known"
        conductor_request = None
        conductor_request_basis = None
        if seat_status == "held" and isinstance(holder, str) and holder.strip():
            conductor_session = holder
            sess_ans = room.session(holder, live=False)
            if not isinstance(sess_ans, dict):
                raise RuntimeError(f"allocator Room read failed: {_answer_error(sess_ans)}")
            if sess_ans.get("error") or sess_ans.get("ok") is False:
                if _error_code(sess_ans) != "not_found":
                    raise RuntimeError(f"allocator Room read failed: {_answer_error(sess_ans)}")
            else:
                sdata = sess_ans.get("data") if isinstance(sess_ans.get("data"), dict) else {}
                raw_model = sdata.get("model")
                conductor_model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else "not known"
                conductor_request = {
                    "requested_model": sdata.get("requested_model"),
                    "requested_ladder": sdata.get("requested_ladder"),
                    "requested_rung": sdata.get("requested_rung"),
                }
                conductor_request_basis = "our act's request"

        return {
            "program": root,
            "program_found": program_found,
            "title": prog_data.get("title") if program_found else "not known",
            "kind": prog_data.get("kind") if program_found else "not known",
            "lifecycle": prog_data.get("lifecycle") if program_found else "not known",
            "paused_until": prog_data.get("paused_until") if program_found else None,
            "shows": prog_data.get("shows") if program_found else "not known",
            "excluded_families": prog_data.get("excluded_families") if program_found else None,
            "seat_status": seat_status,
            "conductor_session": conductor_session,
            "conductor_model": conductor_model,
            "conductor_request": conductor_request,
            "conductor_request_basis": conductor_request_basis,
        }
    finally:
        if owned:
            room.store.close()


def _ladder_block(raw: dict, resolved: dict) -> dict:
    """One seat-ladders/1 block from the typed Room rows: enabled global ladders and caller-scoped roles."""
    if not isinstance(resolved, dict) or resolved.get("error") or resolved.get("ok") is False:
        raise RuntimeError(f"allocator Room read failed: {_answer_error(resolved)}")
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
    return {"seat_ladders": seat_ladders, "roles": roles}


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
#   comment=Composes allocator-statements/1 strictly from Room (queue, active holds, raw/resolved global ladders, and per-root _program via Room.program/seat/session) with zero Workflowy reads and zero running-session fallback; raises loudly on any Room error and writes disk only when --out is given.,
# ]
async def read(wf=None, configured=None, *, now=None, out=None, room=None):
    """Compose allocator-statements/1 strictly from Room (`engine.sqlite3`), writing disk only when `out` is given."""
    del wf
    configured = _settings(configured)
    owned = room is None
    if owned:
        from engine.room import Room
        room = Room.open()
    try:
        queue_answer = room.allocator_queue()
        holds_answer = room.allocator_holds(active_only=True)
        raw_ladders = room.allocator_ladders(overlay_scope=None, resolved=False)
        resolved = room.allocator_ladders(overlay_scope=None, resolved=True)
        for answer in (queue_answer, holds_answer, raw_ladders, resolved):
            if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
                raise RuntimeError(f"the typed allocator is unreadable: {_answer_error(answer)}")
        entries = _queue_entries(queue_answer, holds_answer)
        programs = {}
        for entry in entries:
            root = entry.get("program")
            if root and root not in programs:
                programs[root] = _program(root, room=room)
    finally:
        if owned:
            room.store.close()
    result = _jsonable({
        "schema": "allocator-statements/1", "read_at": time.time() if now is None else now,
        "ladders": {"handle": "engine.sqlite3", "block": _ladder_block(raw_ladders, resolved)},
        "queue": {"handle": configured.get("queue") or "engine.sqlite3", "entries": entries},
        "programs": programs, "errors": [],
    })
    if out is not None:
        _atomic_json(out, result)
    return result


async def _mirror_queue(wf) -> dict | None:
    """Publish the committed queue page strictly through Room after the commit; name any mirror failure in output."""
    if wf is None:
        return None
    from engine.alloc.render import MIRROR_HANDLES, _push_note, _queue_generation, render_queue_mirror
    from engine.room import Room
    handle = MIRROR_HANDLES["queue"]
    room = None
    try:
        room = Room.open()
        queue_rows = _items(room.allocator_queue(include_removed=False))
        holds = _items(room.allocator_holds(active_only=True))
        spikes = _items(room.allocator_spikes(active_only=False))
        snapshot = {
            "queue": queue_rows,
            "holds": holds,
            "blockers": {row["hold_id"]: list(row.get("blockers") or ()) for row in holds if row.get("hold_id")},
            "spikes": spikes,
            "spike_programs": {row["spike_id"]: list(row.get("programs") or ()) for row in spikes if row.get("spike_id")},
            "spike_families": {row["spike_id"]: list(row.get("families") or ()) for row in spikes if row.get("spike_id")},
        }
        text = render_queue_mirror(snapshot)
        generation = _queue_generation(snapshot)
    except Exception as error:  # noqa: BLE001 — SQLite stays committed; name the mirror failure visibly
        detail = " ".join(str(error).split())[:200] or type(error).__name__
        print(f"⚠️ allocator_statements: the queue page was not mirrored: {detail}", file=sys.stderr)
        return {"mirror_synced": False, "handle": handle, "error": detail}
    finally:
        if room is not None:
            room.store.close()
    try:
        await _push_note(wf, handle, text)
    except Exception as error:  # noqa: BLE001 — SQLite stays committed; name the mirror failure visibly
        detail = " ".join(str(error).split())[:200] or type(error).__name__
        print(f"⚠️ allocator_statements: the queue page was not mirrored: {detail}", file=sys.stderr)
        return {"mirror_synced": False, "handle": handle, "error": detail}
    return {"mirror_synced": True, "handle": handle, "mirror_generation": generation}


async def _mirror_ladders(wf) -> dict | None:
    """Publish the committed ladders page strictly through Room, selecting raw global ladders at Room; name any mirror failure in output."""
    if wf is None:
        return None
    from engine.alloc.render import MIRROR_HANDLES, _ladder_generation, _push_note, render_ladders_mirror
    from engine.room import Room
    handle = MIRROR_HANDLES["ladders"]
    room = None
    try:
        room = Room.open()
        raw = _items(room.allocator_ladders(scope_kind="global", resolved=False))
        global_ladders = [
            {**row, "roles_json": json.dumps(list(row.get("roles") or ()), ensure_ascii=False)}
            for row in raw
        ]
        rungs = [rung for row in global_ladders for rung in (row.get("rungs") or ())]
        snapshot = {"ladders": global_ladders, "rungs": rungs}
        text = render_ladders_mirror(snapshot)
        generation = _ladder_generation(snapshot)
    except Exception as error:  # noqa: BLE001 — SQLite stays committed; name the mirror failure visibly
        detail = " ".join(str(error).split())[:200] or type(error).__name__
        print(f"⚠️ allocator_statements: the ladders page was not mirrored: {detail}", file=sys.stderr)
        return {"mirror_synced": False, "handle": handle, "error": detail}
    finally:
        if room is not None:
            room.store.close()
    try:
        await _push_note(wf, handle, text)
    except Exception as error:  # noqa: BLE001 — SQLite stays committed; name the mirror failure visibly
        detail = " ".join(str(error).split())[:200] or type(error).__name__
        print(f"⚠️ allocator_statements: the ladders page was not mirrored: {detail}", file=sys.stderr)
        return {"mirror_synced": False, "handle": handle, "error": detail}
    return {"mirror_synced": True, "handle": handle, "mirror_generation": generation}


async def _write_queue(wf, program, updates: dict, *, caller=None, env=None):
    """One I-3 fenced version-CAS queue-row write, then the Room queue mirror; → whether anything changed."""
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
        writer.set_queue_entry(
            queue_key=row["queue_key"],
            row=updates,
            expected_version=row["version"],
            caller=caller,
            env=env,
        )
    finally:
        store.close()
    await _mirror_queue(wf)
    return True


def _parse_enabled_flag(raw) -> int:
    if isinstance(raw, bool):
        raise ValueError("enabled must be 0 or 1")
    if isinstance(raw, int) and raw in (0, 1):
        return raw
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("1", "true"):
            return 1
        if text in ("0", "false"):
            return 0
    raise ValueError(f"enabled must be 0 or 1 (or true/false), got {raw!r}")


# @beacon[
#   id=oc-allocator-statements@pin,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Pins one program's ladder through one I-3 fenced Allocator.set_ladder or create_ladder act (requiring explicit enabled when creating a new row and writing zero source/no_chinese/default actor), selecting one stored raw ladder by exact ladder_id at Room, then publishes the one-way Room ladders mirror after commit.,
# ]
async def pin(wf, program, ladder, *, off=False, enabled=None, roles=(), caller=None, env=None):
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
        found = next(
            (row for row in _items(room.allocator_ladders(ladder_id=ladder_id, program=prog, resolved=False))
             if row.get("ladder_id") == ladder_id),
            None,
        )
        if found is not None:
            if int(found.get("pinned") or 0) == pinned:
                return False
            writer.set_ladder(
                ladder_id=ladder_id,
                row={"pinned": pinned},
                expected_version=found["version"],
                caller=caller,
                env=env,
            )
        elif off:
            return False
        else:
            if enabled is None:
                raise ValueError("pin requires explicit enabled (0 or 1) when creating a program ladder")
            enabled_val = _parse_enabled_flag(enabled)
            writer.create_ladder(
                row={
                    "ladder_id": ladder_id,
                    "scope_kind": "program",
                    "scope_key": prog,
                    "ladder_name": ladder,
                    "roles_json": list(roles or ()),
                    "pinned": pinned,
                    "enabled": enabled_val,
                },
                rungs=(),
                caller=caller,
                env=env,
            )
    finally:
        store.close()
    await _mirror_ladders(wf)
    return True


# @beacon[
#   id=oc-allocator-statements@hold,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Changes or removes only one program's typed alloc_queue lines_fixed line count through an I-3 fenced Allocator.set_queue_entry act and publishes the one-way Room queue mirror after commit; every other column and every hold is untouched.,
# ]
async def hold(wf, program, lines, *, caller=None, env=None):
    if str(lines) == "off":
        value = None
    else:
        if isinstance(lines, (bool, float)):
            raise ValueError(f"lines_fixed must be a non-negative integer or 'off', got {lines!r}")
        if isinstance(lines, int):
            value = lines
        elif isinstance(lines, str) and lines.strip().isascii() and lines.strip().isdecimal():
            value = int(lines.strip())
        else:
            raise ValueError(f"lines_fixed must be a non-negative integer or 'off', got {lines!r}")
        if value < 0:
            raise ValueError(f"lines_fixed must be a non-negative integer or 'off', got {lines!r}")
    return await _write_queue(wf, program, {"lines_fixed": value}, caller=caller, env=env)


# @beacon[
#   id=oc-allocator-statements@set,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Changes only one program's typed alloc_queue class or care column through an I-3 fenced Allocator.set_queue_entry act, refusing 'ordinary' and invalid class/care values loudly, then publishes the one-way Room queue mirror after commit.,
# ]
async def set(wf, program, key, value, *, caller=None, env=None):
    if key == "care":
        if value is None or isinstance(value, bool):
            raise ValueError("care: use strict, careful, flexible, open, or an importance from 1 to 10")
        if isinstance(value, str):
            text = value.strip().lower()
            if not text:
                raise ValueError("care: use strict, careful, flexible, open, or an importance from 1 to 10")
            value = int(text) if text.isascii() and text.isdecimal() else text
        care, _ = care_value(value)
        return await _write_queue(wf, program, {"care": care}, caller=caller, env=env)
    if key == "class":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        klass = value.strip().lower()
        if klass not in LANGUAGE["classes"]:
            raise ValueError("class: use critical, important, or background; 'ordinary' is refused")
        return await _write_queue(wf, program, {"class": klass}, caller=caller, env=env)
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
#   comment=Removes a named seat from the typed global ladders naming target through I-3 fenced Allocator.set_ladder_rungs acts (admitting role:primary), selecting raw global ladders at Room, and publishes the one-way Room ladders mirror after commit.,
# ]
async def never(wf, seat, target, configured=None, *, agents_dir=None, caller=None, env=None):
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
        for row in _items(room.allocator_ladders(scope_kind="global", resolved=False)):
            named = [str(row.get("ladder_name") or row.get("ladder_id"))]
            named += [str(role) for role in row.get("roles") or ()]
            if target not in named:
                continue
            rungs = [dict(rung) for rung in row.get("rungs") or ()]
            kept = [rung for rung in rungs if not _named_seat(rung, targets, catalog)]
            if len(kept) == len(rungs):
                continue
            writer.set_ladder_rungs(
                ladder_id=row["ladder_id"],
                rungs=kept,
                expected_version=row["version"],
                caller=caller,
                env=env,
            )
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
#   comment=Publishes the supplied cockpit note (a file or - for stdin) in one note edit to the explicit cockpit node named by the caller; reads no settings file or env var and refuses before opening a client when no cockpit node is supplied.,
# ]
async def publish(wf, file, configured=None):
    configured = _settings(configured)
    handle = configured.get("cockpit_node")
    if not handle:
        raise ValueError("Allocator publish requires an explicit --cockpit-node handle.")
    text = read_text_source(file, strip=False, allow_empty=True)
    await wf.read_note(handle)
    answer = await wf.call("node", "edit", {"node_handle": handle, "note": text, "diff": "none"})
    _acknowledged(answer, handle)
    return handle


async def _run(args):
    """Run one command; `read` and `settings` never open a Workflowy client."""
    if args.verb == "settings":
        settings(args.ladders, args.queue, args.cockpit_node)
        return 0
    if args.verb == "read":
        result = await read(out=args.out)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    if args.verb == "publish":
        configured = _settings()
        if args.cockpit_node:
            configured = {**configured, "cockpit_node": args.cockpit_node}
        if not configured.get("cockpit_node"):
            raise ValueError("Allocator publish requires an explicit --cockpit-node handle.")
    async with _workflowy_cls()() as wf:
        if args.verb == "publish":
            handle = await publish(wf, args.file, configured if args.cockpit_node else None)
            print(f"Cockpit published to {handle}.")
            return 0
        if args.verb == "pin":
            changed = await pin(wf, args.program, args.ladder, off=args.off == "off", enabled=args.enabled)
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
#   comment=The slow-path statements command dispatches the Room-only read of engine.sqlite3 (no Workflowy client), the four I-3 fenced corrections (pin, hold, set, never) plus their Room-only post-commit mirrors, and cockpit publication requiring explicit --cockpit-node; all verbs answer help without opening a client.,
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
    pin_parser.add_argument("--enabled", help="required (0 or 1) when creating a new program-scoped ladder")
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
    publish_parser = verbs.add_parser("publish", help="publish a cockpit file to the explicit cockpit node")
    publish_parser.add_argument("--file", required=True, help="the cockpit note: a UTF-8 file, or - for stdin")
    publish_parser.add_argument("--cockpit-node", required=True, help="the cockpit node handle")
    try:
        args = parser.parse_args(argv)
        return asyncio.run(_run(args))
    except SystemExit as exc:
        return 0 if exc.code is None else (int(exc.code) if isinstance(exc.code, int) else 1)
    except Exception as error:
        if type(error).__name__ == "ConductorRetiredError" or getattr(error, "code", None) == "no_authority":
            print(str(error), file=sys.stderr)
            return 5
        print(f"allocator_statements: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
