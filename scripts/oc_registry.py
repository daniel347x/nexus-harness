"""One Conductor registry in ``seats_tenures``, mirrored one way to each program root.

Use ``oc.sh registry read|close|register|activate|snapshot|state PROGRAM``. ``state`` writes the root's
program_interface.state pointer to its one ConductorState (MasterSpec §9.2; --apply). Every Conductor row comes
from the ``seats_tenures`` authority through ``Room``; the Workflowy root carries only the bounded human mirror of
at most two rows (``engine.seats.mirror``), rewritten after the SQLite commit and never read as authority.
``register --authority`` and ``close --reason`` also take ``--authority-file`` / ``--reason-file``
(``-`` is stdin): prefer a file or a quoted heredoc for long prose and for anything holding $, a
backtick or a quote.

Frozen registry archives are retired: nothing here reads or writes a ``sessions_archive`` part.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import re

import yaml
from yaml.nodes import MappingNode, SequenceNode

from oc_common import cap_list, prose_flag

STATE = "state"  # program_interface.state: the program's one ConductorState (MasterSpec §9.2)
STATE_TITLE = re.compile(r"^\W*ConductorState(?:\s*·|\s*$)")  # `⚙️ ConductorState · …`; the emoji is optional


class RegistryError(ValueError):
    """A registry read or move could not be completed without losing evidence."""


def _raw_interface(note):
    """The root's raw ``program_interface`` mapping, with no history projection or archive walk."""
    from oc_common import extract_yaml_block
    block = extract_yaml_block(note or "", "program_interface")
    interface = (block or {}).get("program_interface")
    return interface if isinstance(interface, dict) else None


def _label(row):
    return row.get("ap_id") or str(row.get("id") or row.get("uuid") or "")[:8]


def state_node(root, rows):
    """§9.2's locate step → (node row or None, pointer or None, source 'pointer' | 'title' | None, error or None).

    The root's program_interface.state pointer when it carries one, resolved among `rows`; with no pointer the one
    root child titled `⚙️ ConductorState ·`. A pointer that resolves to no single row, or two titled children, is an
    error naming them: no reader ever falls through to another page. No ConductorState at all is (None, …, None)."""
    from oc_archive_inventory import HandleIndex, title
    interface = _raw_interface((root or {}).get("note"))
    pointer = (interface or {}).get(STATE) or None
    if pointer:
        index = HandleIndex(rows)
        found = index.candidates(str(pointer))
        if len(found) != 1:
            return None, pointer, "pointer", (f"the state pointer {pointer} resolves to "
                                              + (f"{len(found)} nodes" if found else "no node") + " of the program")
        return index.rows[found[0]], pointer, "pointer", None
    named = [r for r in rows if r.get("parent_id") == (root or {}).get("id") and STATE_TITLE.match(title(r))]
    if len(named) > 1:
        return None, None, "title", ("two root children are titled ⚙️ ConductorState ·: "
                                     + ", ".join(_label(r) for r in named))
    return (named[0], None, "title", None) if named else (None, None, None, None)


# @beacon[
#   id=oc-registry@history_dock_handle,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=The program's bounded #pinned Conductor history Dock handle from the read-only SQLite baton (Room.program conductor_history_dock): None cleanly when no store exists, before cutover, or when the program has none; a supplied Room is reused and never closed.,
# ]
def history_dock_handle(program: str, *, room=None) -> str | None:
    """The bounded Conductor history Dock handle, or None (no store, no cutover, or no Dock).

    Strictly a read: a lazily opened `Room` is a `Store.reader()` and is closed here; a caller-supplied
    `room` stays the caller's. Every failure (no engine store, an unmigrated schema, an unknown program)
    is the clean pre-cutover None, never an exception."""
    opened = room is None
    try:
        if opened:
            from engine.room import Room
            room = Room.open()
        answer = room.program(program, index_only=True)
        data = answer.get("data") if isinstance(answer, dict) and answer.get("ok") else None
        value = data.get("conductor_history_dock") if isinstance(data, dict) else None
        return str(value) if value else None
    except Exception:  # noqa: BLE001 — no store, no cutover or an unknown program: nothing to project
        return None
    finally:
        if opened and room is not None:
            room.store.close()


# @beacon[
#   id=oc-registry@state_record,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Read canonical ConductorState through program_interface.state or the one exact titled root child; ambiguous identity or unreadable YAML is an error rather than another state page or a native session verdict.,
# ]
def state_record(root, rows):
    """{'node', 'state', 'pointer', 'source', 'error'}: the program's one ConductorState, decoded (§9.2)."""
    from oc_archive_inventory import decode_record
    node, pointer, source, error = state_node(root, rows)
    out = {"node": node, "state": None, "pointer": pointer, "source": source, "error": error}
    if node is not None:
        out["state"] = decode_record(node.get("note"), "conductor_state")
        if out["state"] is None:
            out["error"] = f"the ConductorState {_label(node)} does not parse"
    return out


def _state_edit(note, handle):
    """(old, new): the one-line change that sets program_interface.state to `handle` and nothing else."""
    value = json.dumps(handle)
    candidates = [(match.group(1)) for match in re.finditer(r"```(?:yaml|yml)?[ \t]*\n(.*?)```", note, re.S)]
    for source in [*candidates, note]:
        try:
            document = yaml.compose(source)
        except yaml.YAMLError:
            continue
        if not isinstance(document, MappingNode):
            continue
        pair = next(((key, owner) for key, owner in document.value if key.value == "program_interface"), None)
        if not pair or not isinstance(pair[1], MappingNode) or pair[1].flow_style or not pair[1].value:
            continue
        header, owner = pair
        starts = [0, *[match.end() for match in re.finditer("\n", source)]]

        def line_at(number):
            start = starts[number]
            end = source.find("\n", start)
            return start, (len(source) if end < 0 else end)
        existing = next(((key, val) for key, val in owner.value if key.value == STATE), None)
        if existing:
            key, val = existing
            if val.end_mark.line != key.start_mark.line:
                raise RegistryError("program_interface.state spans more than one line; set it by hand")
            start, end = line_at(key.start_mark.line)
            return source[start:end], source[start:key.start_mark.index] + STATE + ": " + value
        first = owner.value[0][0]
        head_start, head_end = line_at(header.start_mark.line)
        first_start, first_end = line_at(first.start_mark.line)
        indent = source[first_start:first.start_mark.index]
        return (source[head_start:first_end],
                source[head_start:head_end] + "\n" + indent + STATE + ": " + value + source[head_end:first_end])
    raise RegistryError("No readable program_interface block was found")


# @beacon[
#   id=oc-registry@state_pointer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh registry state "[ap:PROG]" [--target H] [--apply] writes only program_interface.state with exact readback after validating the one titled direct child through shared cached_children. One headings-only listing supports Dock and plain roots without child notes; completed and globally suppressed children are excluded by that shared view. Duplicate/missing titles and wrong targets still refuse even when a pointer is already bound. Dry run by default.,
# ]
async def state_pointer(wf, program, *, target=None, apply=False):
    """Validate the live titled child without fetching child notes, then preview or write the pointer."""
    from oc_archive_inventory import HandleIndex, inventory_row, title
    from oc_common import cached_children
    try:
        _, rows = await cached_children(wf, program)
    except RuntimeError as error:
        raise RegistryError(f"refused: the root {program} could not be read: {str(error)[:200]}") from error
    children = [inventory_row({**child, "note": None}) for child in rows]
    named = [child for child in children if STATE_TITLE.match(title(child))]
    if len(named) > 1:
        raise RegistryError("refused: two root children are titled ⚙️ ConductorState ·: "
                            + ", ".join(_label(c) for c in named) + "; settle which is live by hand")
    if not named:
        raise RegistryError("refused: no direct root child is titled ⚙️ ConductorState ·")
    node = named[0]
    if target is not None and HandleIndex(children).candidates(target) != [node["id"]]:
        raise RegistryError(f"refused: {target} is not the direct root child titled ⚙️ ConductorState · "
                            f"(that is {_label(node)})")
    handle = node.get("ap_id") or node["id"]
    _, note = await wf.read_note(program)
    before = (_raw_interface(note) or {}).get(STATE)
    old, new = _state_edit(note, handle)
    result = {"program": program, "target": handle, "before": before, "changed": old != new, "applied": False}
    if apply and old != new:
        await _edit(wf, program, old, new)
        result["applied"] = True
    return result


async def write_state_pointer(wf, program):
    """The launch's pointer write (§9.2): one line saying what was done or not; never fails a launch."""
    try:
        result = await state_pointer(wf, program, apply=True)
    except Exception as error:  # noqa: BLE001 - the launch's old job never depends on the pointer
        return f"(no state pointer written: {' '.join(str(error).split())[:200]})"
    if not result["changed"]:
        return f"✅ state pointer: {result['target']} (unchanged)"
    return f"✅ state pointer: {result['target']}" + (f" (was {result['before']})" if result["before"] else "")


def sessions_block(note):
    """Exact sessions span plus exact row texts, preserving comments and other fields.

    YAML marks locate the owning mapping, so unrelated sessions keys or Markdown
    prose cannot be mistaken for the registry. Supports indented and indentless
    lists, quoted numbers, flow rows and multiline scalar fields.
    """
    key = "program_interface"
    candidates = [(match.group(1), match.start(1)) for match in
                  re.finditer(r"```(?:yaml|yml)?[ \t]*\n(.*?)```", note, re.S)]
    candidates.append((note, 0))
    for source, base in candidates:
        try:
            document = yaml.compose(source)
        except yaml.YAMLError:
            continue
        if not isinstance(document, MappingNode):
            continue
        owner = next((value for name, value in document.value if name.value == key), None)
        if not isinstance(owner, MappingNode):
            continue
        pair = next(((name, value) for name, value in owner.value if name.value == "sessions"), None)
        if not pair:
            continue
        name, value = pair
        starts = [0, *[match.end() for match in re.finditer("\n", source)]]
        start = starts[name.start_mark.line]
        following = [starts[k.start_mark.line] for k, _ in owner.value if k.start_mark.index > name.start_mark.index]
        owner_end = (starts[owner.end_mark.line] if owner.end_mark.column == 0
                     and owner.end_mark.line < len(starts) else owner.end_mark.index)
        end = min(following) if following else owner_end
        # A fence's closing indentation is not part of the last registry row.
        text = source[start:end].rstrip("\n")
        indent = source[start:name.start_mark.index]
        records = []
        if isinstance(value, SequenceNode):
            row_starts = [starts[row.start_mark.line] for row in value.value]
            for index, row_start in enumerate(row_starts):
                row_end = row_starts[index + 1] if index + 1 < len(row_starts) else end
                raw = source[row_start:row_end].rstrip("\n")
                decoded = yaml.safe_load(raw)
                if not isinstance(decoded, list) or len(decoded) != 1 or not isinstance(decoded[0], dict):
                    raise RegistryError("A registry row cannot be located exactly")
                records.append((decoded[0], raw))
        return text, indent, records
    raise RegistryError(f"No readable {key}.sessions block was found")


def closed(row):
    return bool(re.match(r"^(?:stopped|closed|done|completed|sealed)\b", str(row.get("state") or ""), re.I))


async def _edit(wf, handle, old, new):
    from oc_common import note_json
    if old == new:
        return
    _, before = await wf.read_note(handle)
    if before.count(old) != 1:
        raise RegistryError(f"Registry source at {handle} changed; read it before continuing")
    reply = note_json(await wf.call("node", "edit", {"node_handle": handle, "note_search": old,
                                                   "note_replace": new, "diff": "none"}))
    if not reply or reply.get("success") is False:
        raise RegistryError(f"Registry edit at {handle} was not acknowledged: {reply}")
    _, after = await wf.read_note(handle)
    if after != before.replace(old, new, 1):
        raise RegistryError(f"Registry readback at {handle} differs; inspect it before continuing")


# --------------------------------------------------------------------------------------- the bounded mirror


def _mirror_row(row) -> dict:
    """One Room tenure in the ``Tenure.to_dict`` spelling the mirror renders (tenure state open/ended)."""
    value = dict(row)
    tenure_state = str(value.get("tenure_state") or "").strip().lower()
    if tenure_state:
        value["state"] = "open" if tenure_state == "open" else "ended"
    return value


def render_root_mirror(tenures_rows) -> list[dict]:
    """The bounded human mirror: [predecessor, open] while someone holds the scope, else the latest two closed rows."""
    from engine.seats import mirror
    return mirror.render_mirror_rows([_mirror_row(row) for row in (tenures_rows or [])])


# @beacon[
#   id=oc-registry@sync_root_mirror,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Rewrite only one program root's program_interface block to the bounded human mirror of seats_tenures (at most two rows: predecessor and open, or the latest two closed), draining Room.tenures when no rows are supplied; the register and activate writers reach it only after their SQLite commit and it never writes SQLite, never reads or writes a retired sessions_archive part, and issues no edit when the mirror is already canonical.,
# ]
async def sync_root_mirror(wf, program: str, tenures_rows=None) -> dict:
    """Rewrite only the root's ``program_interface`` YAML block to the bounded mirror; → {changed, rows}."""
    from engine.room import Room
    from engine.seats import mirror
    from oc_common import all_tenures
    if tenures_rows is None:
        room = Room.open()
        try:
            rows = all_tenures(room, program)
        finally:
            room.store.close()
    else:
        rows = tenures_rows
    return await mirror._sync_root_mirror_async(wf, program, [_mirror_row(row) for row in rows])


def _display_state(row) -> str:
    """The CLI's live/closed spelling for one Room tenure (running/stopped)."""
    return "running" if str(row.get("tenure_state") or "").strip().lower() == "open" else "stopped"


def _tenure_rows(program: str) -> list[dict]:
    """Every seats_tenures row of one program, in the registry-row state spelling (running/stopped)."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        rows = all_tenures(room, program)
    finally:
        room.store.close()
    return [{**row, "state": _display_state(row)} for row in rows]


# --------------------------------------------------------------------------------------- the writers


# @beacon[
#   id=oc-registry@register,
#   slice_labels=opc-basic,opc-program-core,opc-addressing,
#   kind=ast,
#   comment=Manual Conductor registration: bind the program's next seats_tenures row in SQLite (one transaction, source launch, the shared four-list handover notice and injected mail) and, immediately after that commit, retire the predecessor through the Door and a handover close before rewriting the root's bounded two-row human mirror; without a session id it allocates the next number and inserts nothing.,
# ]
async def register(wf, program, *, session_id=None, authority, action="resume", human_present=True, briefs=(),
                   model=None, variant=None):
    """The manual startup path: bind the next tenure in SQLite with its handover notice, tear down its predecessor,
    then sync its bounded human mirror."""
    from engine.msg import Mail
    from engine.msg.handover import handover_snapshot
    from engine.room import Room
    from engine.seats import tenures as tenure_crud
    from oc_common import all_tenures
    canon = tenure_crud._canon_scope(f"program:{program}")
    handle = canon[len("program:"):]
    if not session_id:
        # A human-started session with an unknown id is not an adoptable launch reservation: allocate, insert nothing.
        room = Room.open()
        try:
            rows = all_tenures(room, handle)
        finally:
            room.store.close()
        number = max((int(row.get("number") or 0) for row in rows), default=0) + 1
        return {"number": number, "session_id": None, "state": "unknown"}
    room = Room.open_commands()
    try:
        previous = tenure_crud.holder(room.store, room.seats.roles, "conductor", scope=canon)
        notice = handover_snapshot(room.store, canon, handle)
        mail = Mail(room.store, room.seats, meta=room.meta, clock=room.clock)
        bound = tenure_crud.bind(room.store, room.seats.roles, scope=canon, role="conductor", to=session_id,
                                 authority=authority, briefs=briefs, entry_action=action,
                                 human_present=human_present, model=model, variant=variant, source="launch",
                                 mail_send=mail.send, handover_notice=notice)
        if previous is not None and previous.session != bound.session:
            try:
                room.door.retire_session(previous.session)
            except Exception:  # noqa: BLE001 — an offline door never undoes the committed bind
                pass
            try:
                room.close(previous.session, mode="handover", why=f"handed off to -{bound.number:03d}")
            except Exception:  # noqa: BLE001 — the Keeper's handover backstop remains
                pass
        rows = all_tenures(room, handle)
    finally:
        room.store.close()
    await sync_root_mirror(wf, handle, rows)
    return {"number": bound.number, "session_id": bound.session, "state": "running"}


# @beacon[
#   id=oc-registry@activate,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Acknowledge the open Conductor tenure for one number without allocating or binding: read seats_tenures, refuse an unknown number or any ended tenure with RegistryError and zero mutation, and only reconcile the root mirror; an already open tenure is never re-bound and no SQLite row changes (changed=False).,
# ]
async def activate(wf, program, number):
    """Reattach the same numbered session by reconciling the root mirror; no new number, no second bind and no revival
    of a retired tenure."""
    from engine.room import Room
    from engine.seats import tenures as tenure_crud
    from oc_common import all_tenures
    canon = tenure_crud._canon_scope(f"program:{program}")
    handle = canon[len("program:"):]
    room = Room.open()
    try:
        answer = room.tenure(canon, int(number))
        data = answer.get("data") if isinstance(answer, dict) else None
        if not (isinstance(answer, dict) and answer.get("ok") and isinstance(data, dict) and data):
            reason = (answer.get("error") or {}).get("message") if isinstance(answer, dict) else None
            raise RegistryError(reason or f"Session -{int(number):03d} is not in the registry")
        if data.get("tenure_state") != "open":
            raise RegistryError(
                f"Session -{int(number):03d} of {handle} is {data.get('tenure_state') or 'ended'}, "
                "not open; retired tenures cannot be reactivated")
        rows = all_tenures(room, handle)
    finally:
        room.store.close()
    await sync_root_mirror(wf, handle, rows)
    return {"number": int(number), "state": "running", "changed": False}


DEFAULT_CLOSED_LIMIT = 5


def format_read_result(interface, rows, *, number=None, show_all=False):
    """Build the CLI ``registry read`` payload: metadata once (without duplicating ``sessions``) and one
    ``sessions`` list with all live rows plus the newest ``DEFAULT_CLOSED_LIMIT`` closed rows (all rows with
    ``show_all=True``, or just ``--number``). Uses ``oc_common.cap_list`` for the cap line."""
    meta = ({key: value for key, value in interface.items() if key != "sessions"}
            if isinstance(interface, dict) else interface)
    total = len(rows)
    if number is not None:
        shown = [row for row in rows if int(row["number"]) == number]
        return {"program_interface": meta, "sessions": shown, "sessions_total": total}
    live_rows = [row for row in rows if not closed(row)]
    closed_rows = [row for row in rows if closed(row)]
    shown_closed, cap = cap_list(
        closed_rows,
        None if show_all else DEFAULT_CLOSED_LIMIT,
        flag="--all",
        noun="closed",
        tail=True,
    )
    shown = sorted([*live_rows, *shown_closed], key=lambda row: int(row["number"]))
    out = {"program_interface": meta, "sessions": shown, "sessions_total": total}
    if cap is not None:
        out["sessions_omitted"] = len(closed_rows) - len(shown_closed)
        out["more"] = cap
    return out


async def run(args):
    from engine.room import Room
    from engine.seats import tenures as tenure_crud
    from oc_common import WorkflowyHTTP, all_tenures, extract_yaml_block
    mutating = args.command in ("activate", "close", "register") or (
        args.command == "state" and getattr(args, "apply", False))
    if mutating:
        from conductor_fence import require_conductor_hold
        require_conductor_hold(args.program)   # a retired Conductor changes no program's registry
    async with WorkflowyHTTP() as wf:
        if args.command == "read":
            _, note = await wf.read_note(args.program)
            interface = _raw_interface(note) or {}
            return format_read_result(interface, _tenure_rows(args.program), number=args.number,
                                      show_all=getattr(args, "all", False))
        if args.command == "activate":
            return await activate(wf, args.program, args.number)
        if args.command == "state":
            return await state_pointer(wf, args.program, target=args.target, apply=args.apply)
        if args.command == "snapshot":
            from oc_view_story import gather_program
            folder = Path(args.output)
            folder.mkdir(parents=True, exist_ok=True)
            _, note = await wf.read_note(args.program)
            rows = _tenure_rows(args.program)
            packet = await gather_program(args.program, wf=wf, sessions=[], current={}, earlier_records=True,
                                          regather=True)
            (folder / "root.md").write_text(note, encoding="utf-8")
            (folder / "registry.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            (folder / "story.json").write_text(json.dumps(packet, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            (folder / "story.md").write_text(packet.get("text") or "", encoding="utf-8")
            return {"program": args.program, "rows": len(rows), "output": str(folder),
                    "story_rows": len(packet.get("registry") or []),
                    "missing": len((packet.get("coverage") or {}).get("missing") or [])}
        if args.command == "register":
            return await register(wf, args.program, session_id=args.session_id, authority=args.authority,
                                  action=args.action, human_present=not args.no_human, briefs=args.brief,
                                  model=args.model, variant=args.variant)
        if args.command == "close":
            canon = tenure_crud._canon_scope(f"program:{args.program}")
            room = Room.open_commands()
            try:
                ended = tenure_crud.end(room.store, room.seats.roles, scope=canon, role="conductor",
                                        expect=int(args.number), ending="ended")
                if getattr(args, "report", None):
                    tenure_crud.set_report(room.store, canon, "conductor", ended.number, args.report,
                                           expected_version=ended.version)
                rows = all_tenures(room, args.program)
            finally:
                room.store.close()
            await sync_root_mirror(wf, args.program, rows)
            result = {"number": ended.number, "session": ended.session, "state": "ended", "changed": True}
            if getattr(args, "reason", None):
                result["reason"] = args.reason
            return result
        raise SystemExit(f"unknown registry command {args.command}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("read", "close", "register", "activate", "snapshot", "state"):
        child = commands.add_parser(command)
        child.add_argument("program")
        if command == "state":
            child.add_argument("--target", help="the root child titled ⚙️ ConductorState · (default: the one there is)")
            child.add_argument("--apply", action="store_true", help="write the pointer (default: show the change)")
        elif command == "read":
            child.add_argument("--live", action="store_true",
                               help="accepted for compatibility; seats_tenures is the one authority")
            child.add_argument("--number", type=int, help="return only this numbered session row")
            child.add_argument("--all", action="store_true",
                               help=f"include every closed row (default: live plus newest {DEFAULT_CLOSED_LIMIT} closed)")
        elif command == "activate":
            child.add_argument("--number", type=int, required=True)
        elif command == "snapshot":
            child.add_argument("--output", required=True)
        elif command == "close":
            child.add_argument("--number", type=int, required=True)
            child.add_argument("--report")
            prose_flag(child, "--reason", help="a short note recorded beside the close result")
        elif command == "register":
            child.add_argument("--session-id")
            prose_flag(child, "--authority", required=True,
                       help="the program's authority, in the human's words and with where they were said")
            child.add_argument("--action", default="resume", choices=("new", "seeded", "resume", "seal"))
            child.add_argument("--brief", action="append", default=[])
            child.add_argument("--no-human", action="store_true")
            child.add_argument("--model")
            child.add_argument("--variant")
    try:
        result = asyncio.run(run(parser.parse_args()))
    except Exception as error:
        raise SystemExit(f"Registry operation incomplete: {error}") from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
