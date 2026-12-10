"""One Conductor registry: live root rows and an untagged writable archive fixture, written in parts.

Use ``oc.sh registry read|compact|close|register|activate|state PROGRAM``. ``state`` writes the root's
program_interface.state pointer to its one ConductorState (MasterSpec §9.2; --apply). Closed rows are copied
and read back before their exact source spans are removed. Repeating an interrupted
move adopts the existing fixture and converges without duplicating a row. Readers
merge by number, with a still-present root row winning during that copy/delete seam.
The source note strings are never hydrated or reformatted by a reader.
``register --authority`` and ``close --reason`` also take ``--authority-file`` / ``--reason-file``
(``-`` is stdin): prefer a file or a quoted heredoc for long prose and for anything holding $, a
backtick or a quote.

The archive is a sequence of parts (MasterSpec §9.1, A-10). The root's ``sessions_archive`` names the open part.
A part that a write would take past PART_BYTES is closed: the next part is created naming every earlier part,
the root's pointer moves to it, and the closed part is frozen and never written again. Every reader follows the
parts in order and reads exactly what one archive would hold.
"""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import re
import sys
import textwrap
import threading

import yaml
from yaml.nodes import MappingNode, SequenceNode

from oc_common import cap_list, prose_flag

ARCHIVE_KEY = "conductor_sessions_archive"
ARCHIVE_TITLE = "🗃️ Conductor sessions archive"
POINTER = "sessions_archive"
VERSION = "sessions_archive_version"
# §9.1: a part closes when a write would take it past this size, the spec's page-turn size (turn_page_kib, 64).
PART_BYTES = 64 * 1024
PART = "part"  # a later part's place in the archive (2, 3, …); the first part, schema 1, carries none
EARLIER = "earlier"  # a later part's earlier parts, oldest first: written once, when the part is created
STATE = "state"  # program_interface.state: the program's one ConductorState (MasterSpec §9.2)
STATE_TITLE = re.compile(r"^\W*ConductorState(?:\s*·|\s*$)")  # `⚙️ ConductorState · …`; the emoji is optional
_cache = {}
_cache_lock = threading.RLock()


class RegistryError(ValueError):
    """A registry read or move could not be completed without losing evidence."""


def live_registry(note):
    """Pure root parser, including legacy roots; never follows the archive pointer."""
    from oc_view import extract_yaml_block
    block = extract_yaml_block(note or "", "program_interface")
    interface = (block or {}).get("program_interface")
    if not isinstance(interface, dict):
        return None, []
    return interface, [row for row in interface.get("sessions") or [] if isinstance(row, dict)]


def archive_record(note):
    """One archive part → {'part', 'earlier', 'sessions', 'program'}; a part that does not parse raises (§9.1).

    Schema 1 is a first part (every archive written before §9.1 is one); schema 2 is a later part, which names its
    place (`part: N`) and every earlier part, oldest first (`earlier`), as they were when it was created."""
    from oc_view import extract_yaml_block
    try:
        block = yaml.safe_load(note or "")
    except yaml.YAMLError:
        block = None
    if not isinstance(block, dict) or ARCHIVE_KEY not in block:
        block = extract_yaml_block(note or "", ARCHIVE_KEY)
    value = (block or {}).get(ARCHIVE_KEY)
    if not isinstance(value, dict) or value.get("schema_version") not in (1, 2):
        raise RegistryError("The Conductor sessions archive has no readable version 1 or 2 record")
    rows = value.get("sessions") or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RegistryError("The Conductor sessions archive has an unreadable sessions list")
    place, earlier = value.get(PART, 1), value.get(EARLIER) or []
    if value["schema_version"] == 1:
        valid = place == 1 and not earlier
    else:
        valid = (type(place) is int and place >= 2 and isinstance(earlier, list) and len(earlier) == place - 1
                 and all(isinstance(handle, str) and handle for handle in earlier))
    if not valid:
        raise RegistryError("The Conductor sessions archive part names its place or its earlier parts unreadably")
    return {"part": place, "earlier": list(earlier), "sessions": rows, "program": value.get("program")}


def archive_rows(note):
    """One part's own rows, in note order: a whole archive's rows only when it was never split (§9.1)."""
    return archive_record(note)["sessions"]


def _numbers(rows):
    numbers = [int(row["number"]) for row in rows]
    if len(numbers) != len(set(numbers)):
        raise RegistryError("The registry contains duplicate session numbers")
    return numbers


def _identity(row):
    """A row without its lifecycle fields: what no later copy of the same session may change."""
    return {key: value for key, value in row.items() if key not in ("state", "report")}


# @beacon[
#   id=oc-registry@history_rows,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=§9.1's one reading of the archive's parts: every part's rows in chain order as one numeric history, exactly as one archive. Each part must stand at its place and name exactly the parts before it, and every part the open part names must be given; a session copied again into a later part (closed again after its part was closed) takes that later copy, which may differ only in state and report. Anything else is a RegistryError naming the parts, never a shorter registry (A-3).,
# ]
def history_rows(notes, handles=None):
    """[row, …] by number across `notes`: every part of one archive in chain order, the open part last (§9.1).

    `handles`, in the same order, only names the parts in errors; without them the open part's own list does."""
    notes = list(notes)
    if not notes:
        return []
    names = list(handles) if handles is not None else []

    def parse(index):
        try:
            return archive_record(notes[index])
        except RegistryError as error:
            where = names[index] if index < len(names) else f"part {index + 1}"
            raise RegistryError(f"Cannot read registry history at {where}: {error}") from error

    last = parse(len(notes) - 1)
    chain = last["earlier"]
    names = names or [*chain, "the open part"]
    if len(chain) != len(notes) - 1:
        raise RegistryError(f"The Conductor sessions archive has {len(chain) + 1} parts and {len(notes)} were read: "
                            "every part is read (§9.1)")
    by_number, where = {}, {}
    for index, record in enumerate([*map(parse, range(len(notes) - 1)), last]):
        if record["part"] != index + 1 or record["earlier"] != chain[:index]:
            raise RegistryError(f"Registry archive part {names[index]} does not stand at place {index + 1} of its chain")
        _numbers(record["sessions"])
        for row in record["sessions"]:
            number = int(row["number"])
            if number in by_number and _identity(by_number[number]) != _identity(row):
                raise RegistryError(f"Session -{number:03d} differs between registry archive parts "
                                    f"{names[where[number]]} and {names[index]}")
            by_number[number], where[number] = row, index
    return [by_number[number] for number in sorted(by_number)]


def merged_registry(note, archive_note=None):
    """Pure full-registry projection. Root duplicates win until the move finishes.

    `archive_note` is the archive: one note (an archive never split) or every part's note in chain order, the open
    part last (§9.1). An open part that names parts it was not given is an error, never a partial registry."""
    interface, live = live_registry(note)
    if interface is None:
        return None, []
    if archive_note is None:
        return merge_rows(interface, [])
    return merge_rows(interface, history_rows([archive_note] if isinstance(archive_note, str) else archive_note))


def merge_rows(interface, history):
    """The same numeric union when a caller already parsed its raw interface."""
    live = [row for row in interface.get("sessions") or [] if isinstance(row, dict)]
    _numbers(history)
    _numbers(live)
    by_number = {int(row["number"]): row for row in history}
    by_number.update((int(row["number"]), row) for row in live)
    rows = [by_number[number] for number in sorted(by_number)]
    return {**interface, "sessions": rows}, rows


def registry_in_inventory(interface, rows):
    """Resolve history from an already-read complete subtree, without more I/O.

    Every archive part comes from the inventory. A part it does not hold (one a cut has already taken out of the
    program, §9.1) comes from the parts this process read for the same root revision (read_registry's cache); a
    part found in neither is a RegistryError naming it, never a shorter registry (A-3)."""
    key = _key(interface or {})
    if not key:
        return interface
    from oc_archive_inventory import HandleIndex
    index = HandleIndex(rows)
    with _cache_lock:
        known = dict(_cache.get(key) or ())

    def note_of(handle):
        note = _inventory_note(index, handle)
        note = known.get(handle) if note is None else note
        if note is None:
            raise RegistryError(f"Registry archive {handle} is not uniquely present in the complete inventory")
        return note

    open_note = note_of(key[0])
    chain = _chain(key[0], open_note)
    return merge_rows(interface, history_rows([*map(note_of, chain[:-1]), open_note], chain))[0]


def _inventory_note(index, handle):
    """The note of `handle` in a complete row inventory when exactly one row is it, else None."""
    found = index.candidates(handle) if index is not None else []
    return (index.rows[found[0]].get("note") or "") if len(found) == 1 else None


def _chain(pointer, note):
    """[every earlier part…, pointer]: the parts the open part names, oldest first (§9.1)."""
    try:
        return [*archive_record(note)["earlier"], str(pointer)]
    except RegistryError as error:
        raise RegistryError(f"Cannot read registry history at {pointer}: {error}") from error


# @beacon[
#   id=oc-registry@archive_parts,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Reads every part of a program's Conductor sessions archive (§9.1) from the root's pointer: the open part, then each earlier part it names, oldest first. Each part comes from the caller's complete inventory when it holds it exactly, else from this process's cache for the root revision, else by handle (a part a cut has taken out of Workflowy is answered read-only by the daemon). The parts are checked as one chain; a part it cannot read is a RegistryError naming it, never an empty part (A-3).,
# ]
async def archive_parts(wf, pointer, *, inventory=None, cached=None):
    """[(handle, note)] of every part, oldest first, ending with the open part `pointer` names."""
    from oc_archive_inventory import HandleIndex
    index = HandleIndex(inventory) if inventory is not None else None
    known = dict(cached or ())

    async def note_of(handle):
        note = _inventory_note(index, handle)
        note = known.get(handle) if note is None else note
        if note is None:
            try:
                _, note = await wf.read_note(handle)
            except Exception as error:
                raise RegistryError(f"Cannot read registry history at {handle}: {error}") from error
        return note

    open_note = await note_of(str(pointer))
    chain = _chain(pointer, open_note)
    parts = [*[(handle, await note_of(handle)) for handle in chain[:-1]], (chain[-1], open_note)]
    history_rows([note for _, note in parts], chain)  # one chain, every part readable, or a named problem
    return parts


def _key(interface):
    pointer = interface.get(POINTER)
    if isinstance(pointer, list) and len(pointer) == 1:
        pointer = f"[{pointer[0]}]"
    if isinstance(pointer, dict):
        pointer = pointer.get("handle")
    return (str(pointer), interface.get(VERSION)) if pointer else None


def archive_handle(interface):
    key = _key(interface or {})
    return key[0] if key else ""


def _label(row):
    return row.get("ap_id") or str(row.get("id") or row.get("uuid") or "")[:8]


def state_node(root, rows):
    """§9.2's locate step → (node row or None, pointer or None, source 'pointer' | 'title' | None, error or None).

    The root's program_interface.state pointer when it carries one, resolved among `rows`; with no pointer the one
    root child titled `⚙️ ConductorState ·`. A pointer that resolves to no single row, or two titled children, is an
    error naming them: no reader ever falls through to another page. No ConductorState at all is (None, …, None)."""
    from oc_archive_inventory import HandleIndex, title
    interface, _ = live_registry((root or {}).get("note"))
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
    before = (live_registry(note)[0] or {}).get(STATE)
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


# @beacon[
#   id=oc-registry@read_registry,
#   slice_labels=opc-basic,opc-boom,opc-claude-seats,opc-program-core,opc-data-map,
#   kind=ast,
#   comment=Read live Conductor bindings or merge every archived part in numeric order using exact inventory then revision-cached history; root copies remain authoritative and an unreadable part never becomes a shorter registry.,
# ]
async def read_registry(wf, note, *, history=True, cache=True, inventory=None):
    """Full or live-only registry, using a supplied inventory before any archive I/O, across every part (§9.1)."""
    interface, rows = live_registry(note)
    key = _key(interface or {}) if history else None
    if not key:
        return interface, rows
    cached = None
    if cache:
        with _cache_lock:
            cached = _cache.get(key)
    parts = await archive_parts(wf, key[0], inventory=inventory, cached=cached)
    if cache:
        with _cache_lock:
            for old in list(_cache):
                if old[0] == key[0]:
                    del _cache[old]
            _cache[key] = tuple(parts)
    return merged_registry(note, [part for _, part in parts])


def registry_from_note(note, *, history=True):
    """Backward-compatible sync reader, also used by the unchanged App's registry_rows.

    Ordinary notes remain pure. A migrated note loads its history on demand once
    per archive revision in this process. A running async caller uses a separate
    connection/thread rather than nesting its event loop. New async code passes
    its existing client to read_registry instead.
    """
    interface, rows = live_registry(note)
    if not history or not _key(interface or {}):
        return interface, rows
    key = _key(interface)
    with _cache_lock:
        saved = _cache.get(key)
    if saved is not None:
        return merged_registry(note, [part for _, part in saved])

    async def read():
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            return await read_registry(wf, note)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(read())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(read())).result()


def sessions_block(note, *, archive=False):
    """Exact sessions span plus exact row texts, preserving comments and other fields.

    YAML marks locate the owning mapping, so unrelated sessions keys or Markdown
    prose cannot be mistaken for the registry. Supports indented and indentless
    lists, quoted numbers, flow rows and multiline scalar fields.
    """
    key = ARCHIVE_KEY if archive else "program_interface"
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


def _row_text(raw, indent):
    return textwrap.indent(textwrap.dedent(raw), indent)


def _session_text(indent, records):
    if not records:
        return indent + "sessions: []"
    return indent + "sessions:\n" + "\n".join(_row_text(raw, indent + "  ") for _, raw in records)


def closed(row):
    return bool(re.match(r"^(?:stopped|closed|done|completed|sealed)\b", str(row.get("state") or ""), re.I))


def _changed_row(row, raw, *, report=None, reason=None, state="stopped"):
    """Change lifecycle fields without reserializing binding comments or unknown fields."""
    changed = copy.deepcopy(row)
    changed["state"] = state
    if report is not None:
        changed["report"] = report
    if raw.lstrip().startswith("- {"):
        return changed, yaml.safe_dump([changed], sort_keys=False, allow_unicode=True).rstrip()
    indent = re.match(r"\s*", raw.splitlines()[0]).group() + "  "
    match = re.search(rf"^{re.escape(indent)}state:[^\n]*", raw, re.M)
    line = indent + "state: " + state + ("     # " + " ".join(reason.splitlines()) if reason else "")
    result = (raw if match and row.get("state") == state and reason is None else
              raw[:match.start()] + line + raw[match.end():] if match else raw + "\n" + line)
    if report is not None:
        match = re.search(rf"^{re.escape(indent)}report:[^\n]*", result, re.M)
        line = indent + "report: " + json.dumps(report, ensure_ascii=False)
        result = result[:match.start()] + line + result[match.end():] if match else result + "\n" + line
    return changed, result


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


def _pointer_edit(note, handle, version):
    old, indent, _ = sessions_block(note)
    interface, _ = live_registry(note)
    start, end = note.index(old), note.index(old) + len(old)
    changes, additions = [], ""
    for key, value in ((POINTER, json.dumps(handle)), (VERSION, str(version))):
        if key in interface:
            matches = list(re.finditer(rf"^{re.escape(indent)}{key}:[^\n]*", note, re.M))
            if len(matches) != 1:
                raise RegistryError(f"The registry field {key} cannot be located uniquely")
            match = matches[0]
            start, end = min(start, match.start()), max(end, match.end())
            changes.append((match.group(), indent + key + ": " + value))
        else:
            additions += "\n" + indent + key + ": " + value
    region = note[start:end]
    replacement = region
    for before, after in changes:
        replacement = replacement.replace(before, after, 1)
    return region, replacement + additions


async def _archive(wf, program, note):
    """The archive's parts, the open part last → (parts, note): every part of a linked archive (§9.1), or the first
    part adopted (a fixture left unlinked by an interrupted create) or created, then linked."""
    from oc_common import note_json
    interface, _ = live_registry(note)
    key = _key(interface or {})
    if key:
        return await archive_parts(wf, key[0]), note
    found = []
    for child in await wf.children(program):
        if ARCHIVE_TITLE in child.get("name", ""):
            candidate = child.get("uuid") or child.get("id")
            _, archive = await wf.read_note(candidate)
            block = yaml.safe_load(archive) or {}
            if (block.get(ARCHIVE_KEY) or {}).get("program") == program:
                found.append((candidate, archive))
    if len(found) > 1:
        raise RegistryError("More than one Conductor sessions archive belongs to this program")
    if found:
        handle, archive = found[0]
    else:
        archive = (f"{ARCHIVE_KEY}:\n  schema_version: 1\n"
                   f"  program: {json.dumps(program)}\n  sessions: []")
        reply = note_json(await wf.call("anchor", "point.capture", {
            "parent_handle": program, "name": ARCHIVE_TITLE, "content": archive, "ap_id": "auto", "record_kind": "log"}))
        detail = (reply or {}).get("detail") or {}
        handle = detail.get("ap_id") or (reply or {}).get("ap_id") or (detail.get("root_node_ids") or [None])[0]
        if not reply or reply.get("success") is False or not handle:
            raise RegistryError(f"Registry archive creation was not acknowledged: {reply}")
        _, saved = await wf.read_note(handle)
        # Workflowy's text reader may put one presentation blank after its name
        # banner. Accept that framing only; all archive content still matches.
        if saved not in (archive, "\n" + archive):
            raise RegistryError(f"Registry archive {handle} did not read back exactly")
        archive = saved
    old, new = _pointer_edit(note, handle, 0)
    await _edit(wf, program, old, new)
    return [(handle, archive)], note.replace(old, new, 1)


def _bytes(text):
    return len(text.encode("utf-8"))


def _latest(parts):
    """{number: (row, raw text, place)}: each session's newest copy across the parts (a later part supersedes)."""
    out = {}
    for place, (_, text) in enumerate(parts):
        for row, raw in sessions_block(text, archive=True)[2]:
            out[int(row["number"])] = (row, raw, place)
    return out


# @beacon[
#   id=oc-registry@close_part,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=§9.1: closes the open part of a program's Conductor sessions archive and starts the next as record_kind log. The next part names every earlier part (created once with point.capture, or adopted when an interrupted start already made it), the root's pointer moves to it, then the closed part is frozen (mark_quietly, basis write_once, its basis_ref the next part); on a daemon without node.freeze it is closed anyway, with one line saying so. A closed part is never written again.,
# ]
async def close_part(wf, program, parts):
    """Start a log-kind part → (parts with it last, {'part', 'next', 'frozen', 'note'}) for the closed part."""
    from oc_common import note_json
    from oc_freeze import mark_quietly
    closing, earlier, place = str(parts[-1][0]), [str(handle) for handle, _ in parts], len(parts) + 1
    content = (f"{ARCHIVE_KEY}:\n  schema_version: 2\n  program: {json.dumps(program)}\n  {PART}: {place}\n"
               f"  {EARLIER}: {json.dumps(earlier)}\n  sessions: []")
    name = f"{ARCHIVE_TITLE} · part {place}"
    found = []
    for child in await wf.children(program):
        if not re.search(re.escape(name) + r"(?!\d)", child.get("name", "")):
            continue
        candidate = child.get("uuid") or child.get("id")
        _, text = await wf.read_note(candidate)
        try:
            record = archive_record(text)
        except RegistryError:
            continue
        if record["part"] == place and record["earlier"] == earlier:
            found.append((str(candidate), text))  # an interrupted start already created it
    if len(found) > 1:
        raise RegistryError(f"More than one part {place} of this program's Conductor sessions archive exists")
    if found:
        handle, text = found[0]
    else:
        reply = note_json(await wf.call("anchor", "point.capture", {
            "parent_handle": program, "name": name, "content": content, "ap_id": "auto", "record_kind": "log"}))
        detail = (reply or {}).get("detail") or {}
        handle = detail.get("ap_id") or (reply or {}).get("ap_id") or (detail.get("root_node_ids") or [None])[0]
        if not reply or reply.get("success") is False or not handle:
            raise RegistryError(f"Registry archive part creation was not acknowledged: {reply}")
        _, text = await wf.read_note(handle)
        if text not in (content, "\n" + content):
            raise RegistryError(f"Registry archive part {handle} did not read back exactly")
    _, note = await wf.read_note(program)
    interface, _ = live_registry(note)
    key = _key(interface or {})
    if not key or key[0] != closing:
        raise RegistryError("The registry archive pointer changed; no part was closed")
    old, new = _pointer_edit(note, handle, int((interface or {}).get(VERSION) or 0) + 1)
    await _edit(wf, program, old, new)
    # The pointer has left the part, so nothing writes it again; the freeze makes the daemon refuse any write.
    _, line = await mark_quietly(wf, "freeze", [closing], basis="write_once", basis_ref=str(handle),
                                 by="oc.sh registry")
    if line:
        print(f"🗃️ registry archive part {closing} is closed, part {place} {handle} is open {line}", file=sys.stderr)
    return [*parts, (str(handle), text)], {"part": closing, "next": str(handle), "frozen": line is None, "note": line}


def _fits(text, addition):
    return _bytes(text) + 1 + _bytes(addition) <= PART_BYTES


async def _publish_rows(wf, program, parts, records):
    """Write closed rows into the archive's open part in row-boundary chunks, a part at a time (§9.1) → (parts,
    closed): the parts after the write, the open part last, and one entry per part this write closed.

    A full part (PART_BYTES) is closed before anything is written. A row whose newest copy is in the open part is
    updated in place; a row new to the archive, or whose copy is in a closed part, goes into the open part in
    numeric place, and a copy there supersedes the closed one. A row that would take a part holding rows past
    PART_BYTES closes it and starts the next. Then the complete ordered history is verified."""
    from oc_common import note_json
    history, start, closed = _latest(parts), len(parts) - 1, []
    if _bytes(parts[-1][1]) >= PART_BYTES and sessions_block(parts[-1][1], archive=True)[2]:
        parts, entry = await close_part(wf, program, parts)
        closed.append(entry)
    pending = []
    for row, raw in records:
        number = int(row["number"])
        known = history.get(number)
        if known and known[0] == row:
            continue
        if known and _identity(known[0]) != _identity(row):
            # A source row may have gained its final report during a failed move; nothing else may differ.
            raise RegistryError(f"Session -{number:03d} differs between the root and archive; neither row was removed")
        if known and known[2] == len(parts) - 1:
            before = known[1]
            await _edit(wf, parts[-1][0], before, _row_text(raw, re.match(r"\s*", before).group()))
        else:
            pending.append((row, raw))
    pending.sort(key=lambda item: int(item[0]["number"]))
    while pending:
        handle = parts[-1][0]
        _, current = await wf.read_note(handle)
        old, indent, present = sessions_block(current, archive=True)
        numbers = [int(row["number"]) for row, _ in present]
        if numbers != sorted(numbers):
            raise RegistryError("The archive's rows are not in numeric order")
        first = _row_text(pending[0][1], indent + "  ")
        if present and not _fits(current, first):
            parts, entry = await close_part(wf, program, parts)
            closed.append(entry)
            continue
        later = next(((row, raw) for row, raw in present if int(row["number"]) > int(pending[0][0]["number"])), None)
        if later:
            # A delayed close inserts before the open part's next row, without rewriting history.
            pending.pop(0)
            await _edit(wf, handle, later[1], first + "\n" + later[1])
            continue
        chunk, addition = [], ""
        while pending:
            joined = (addition + "\n" if chunk else "") + _row_text(pending[0][1], indent + "  ")
            if chunk and (len(joined) >= 60000 or not _fits(current, joined)):
                break
            chunk.append(pending.pop(0))
            addition = joined
        if not present:
            await _edit(wf, handle, old, _session_text(indent, chunk))
            continue
        separator = "" if current.endswith("\n") else "\n"
        reply = note_json(await wf.call("node", "append_note", {
            "node_handle": handle, "text": addition, "separator": separator}))
        if not reply or reply.get("success") is False:
            raise RegistryError(f"Registry append at {handle} was not acknowledged: {reply}")
        _, after = await wf.read_note(handle)
        if after != current + separator + addition:
            raise RegistryError(f"Registry append at {handle} did not read back exactly")
    fresh = list(parts[:start])
    for handle, _ in parts[start:]:
        fresh.append((handle, (await wf.read_note(handle))[1]))
    wanted = {number: known[0] for number, known in history.items()}
    wanted.update((int(row["number"]), row) for row, _ in records)
    if history_rows([text for _, text in fresh], [handle for handle, _ in fresh]) != [wanted[n] for n in sorted(wanted)]:
        raise RegistryError(f"Registry archive {fresh[-1][0]} does not contain the exact ordered rows")
    return fresh, closed


# @beacon[
#   id=oc-registry@move_closed_rows,
#   slice_labels=opc-basic,opc-claude-seats,opc-archive,opc-program-core,
#   kind=ast,
#   comment=Archive authored closed Conductor rows with exact comments and numeric identity; acknowledge and read back each copy before root removal and rotate full parts without deleting native sessions or interpreting closed as process death.,
# ]
async def move_closed_rows(wf, program, *, close_numbers=(), report=None, reason=None, close_all=False):
    """Close selected rows and compact all already-closed rows; never infer closure from idle.

    → {'moved', 'archive' (the open part), 'live', 'rows'}, plus 'closed' when this move closed a part (§9.1)."""
    _, note = await wf.read_note(program)
    interface, live = live_registry(note)
    if interface is None:
        raise RegistryError("This root has no program_interface registry")
    _, _, records = sessions_block(note)
    _numbers(live)
    requested = {int(number) for number in close_numbers}
    retained, moving = [], []
    for row, raw in records:
        if close_all and closed(row):
            moving.append((row, raw))
        elif close_all or int(row["number"]) in requested:
            moving.append(_changed_row(row, raw, report=report, reason=reason))
        elif closed(row):
            moving.append((row, raw))
        else:
            retained.append((row, raw))
    if requested and report is not None and requested - set(_numbers(live)):
        key = _key(interface)
        if key:
            history = _latest(await archive_parts(wf, key[0]))  # each session's newest copy, in any part
            for number, (row, raw, _) in sorted(history.items()):
                if number in requested and number not in _numbers(live) and row.get("report") != report:
                    moving.append(_changed_row(row, raw, report=report, reason=reason))
    if not moving:
        if requested:
            _, all_rows = await read_registry(wf, note)
            if requested - set(_numbers(all_rows)):
                raise RegistryError("The requested session number is not in this program's registry")
        return {"moved": [], "archive": (interface or {}).get(POINTER), "live": len(retained)}
    _, before_rows = await read_registry(wf, note, cache=False)
    if requested - set(_numbers(before_rows)):
        raise RegistryError("The requested session number is not in this program's registry")
    parts, _ = await _archive(wf, program, note)
    parts, closed_parts = await _publish_rows(wf, program, parts, moving)
    handle = parts[-1][0]
    # No source row is removed unless the exact row copied is still present.
    _, current = await wf.read_note(program)
    if sessions_block(current)[2] != records:
        raise RegistryError("The live registry changed during the archive copy; no source rows were removed")
    current_key = _key(live_registry(current)[0])
    if not current_key or current_key[0] != str(handle):
        raise RegistryError("The registry archive pointer changed; no source rows were removed")
    old, indent, _ = sessions_block(current)
    replacement = _session_text(indent, retained)
    version = int((live_registry(current)[0] or {}).get(VERSION) or 0) + 1
    version_line = re.search(rf"^{re.escape(indent)}{VERSION}:[^\n]*", current, re.M)
    if not version_line:
        raise RegistryError("The archive pointer has no revision line")
    pointer_line = re.search(rf"^{re.escape(indent)}{POINTER}:[^\n]*", current, re.M)
    if not pointer_line:
        raise RegistryError("The archive pointer cannot be located")
    # One lexical span covers sessions plus its adjacent pointer/version keys.
    start = min(current.index(old), version_line.start(), pointer_line.start())
    stop = max(current.index(old) + len(old), version_line.end(), pointer_line.end())
    region = current[start:stop]
    new_region = region.replace(old, replacement, 1)
    new_region = re.sub(rf"(?m)^{re.escape(indent)}{VERSION}:[^\n]*",
                        indent + VERSION + ": " + str(version), new_region)
    await _edit(wf, program, region, new_region)
    _, final = await wf.read_note(program)
    expected = {int(row["number"]): row for row in before_rows}
    expected.update((int(row["number"]), row) for row, _ in moving)
    _, combined = merged_registry(final, [text for _, text in parts])
    if combined != [expected[number] for number in sorted(expected)]:
        raise RegistryError("The full registry changed during the move; inspect both notes")
    with _cache_lock:
        _cache[(str(handle), version)] = tuple(parts)
    result = {"moved": [int(row["number"]) for row, _ in moving], "archive": handle, "live": len(retained),
              "rows": len(combined)}
    if closed_parts:
        result["closed"] = closed_parts
    return result


# @beacon[
#   id=oc-registry@register,
#   slice_labels=opc-basic,opc-program-core,opc-addressing,
#   kind=ast,
#   comment=Manual Conductor registration path allocating the next row number from full history across all three backends (Claude, Antigravity/Neon, and OpenCode) via rules.backend_of.,
# ]
async def register(wf, program, *, session_id=None, authority, action="resume", human_present=True, briefs=(),
                   model=None, variant=None):
    """The manual startup path: allocate from full history, append one live row."""
    from engine.meta.rules import backend_of
    from oc_launch import compose_row
    await move_closed_rows(wf, program)
    _, note = await wf.read_note(program)
    _, rows = await read_registry(wf, note)
    number = max((int(row["number"]) for row in rows), default=0) + 1
    old, indent, records = sessions_block(note)
    raw = compose_row(number, action, human_present, authority, list(briefs), indent + "  ").rstrip()
    row = yaml.safe_load(raw)[0]
    if session_id:
        backend = backend_of(session_id)
        execution = {"backend": backend, "id": session_id}
        if model:
            execution.update(model=model, variant=variant)
        if backend != "opencode":
            raw = re.sub(r"opencode_session_id:[^\n]*", "execution: " + json.dumps(execution), raw, count=1)
        else:
            raw = re.sub(r"opencode_session_id:[^\n]*", "opencode_session_id: " + json.dumps(session_id), raw, count=1)
            if model:
                raw += "\n" + indent + "    execution: " + json.dumps(execution)
        row = yaml.safe_load(raw)[0]
    else:
        # A human-started session with an unknown id is not an adoptable launch reservation.
        raw = raw.replace("state: registered", "state: unknown", 1)
        row["state"] = "unknown"
    await _edit(wf, program, old, _session_text(indent, [*records, (row, raw)]))
    return {"number": number, "session_id": session_id, "state": row["state"]}


# @beacon[
#   id=oc-registry@activate,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Reattaches one existing Conductor session by restoring only its own numbered row to the live root; keeps the closed archive copy as history, allocates no number and leaves an unbound launch reservation adoptable.,
# ]
async def activate(wf, program, number):
    """Reattach the same numbered session, copying only its own row back to the live root.

    The archived copy remains closed; the live copy is authoritative until its
    next close updates the archive. This is not a new session or a new number.
    """
    _, note = await wf.read_note(program)
    interface, _ = live_registry(note)
    old, indent, records = sessions_block(note)
    found = next(((row, raw) for row, raw in records if int(row["number"]) == int(number)), None)
    if found:
        from oc_binding import is_reservation
        if is_reservation(found[0]):
            return {"number": int(number), "state": "registered", "changed": False, "pending_binding": True}
    if found and found[0].get("state") == "running":
        return {"number": int(number), "state": "running", "changed": False}
    if found:
        replacement = _changed_row(*found, state="running")
        records = [replacement if int(row["number"]) == int(number) else (row, raw) for row, raw in records]
    else:
        key = _key(interface or {})
        if not key:
            raise RegistryError(f"Session -{int(number):03d} is not in the registry")
        found = _latest(await archive_parts(wf, key[0])).get(int(number))  # its newest copy, in any part (§9.1)
        if not found:
            raise RegistryError(f"Session -{int(number):03d} is not in the registry")
        records.append(_changed_row(found[0], found[1], state="running"))
        records.sort(key=lambda item: int(item[0]["number"]))
    await _edit(wf, program, old, _session_text(indent, records))
    return {"number": int(number), "state": "running", "changed": True}


async def fill_live_models(wf, program):
    """Add model facts to surviving bound rows, from their binding or predecessor.

    This leaves old row fields and binding comments intact. It supplies the
    unchanged allocator's current-row reader without expanding root history.
    """
    from oc_binding import row_binding
    from oc_launch import binding_line, model_from_binding
    _, note = await wf.read_note(program)
    _, _, records = sessions_block(note)
    previous, changed = None, []
    for row, raw in records:
        execution = row.get("execution") or {}
        known = ((execution["model"], execution.get("variant")) if execution.get("model") else
                 model_from_binding(binding_line(raw, int(row["number"]))))
        known = known or previous
        if known:
            previous = known
        binding = row_binding(row)
        if closed(row) or not binding or binding[0] == "invalid" or not known or execution.get("model"):
            continue
        value = {**execution, "backend": binding[0], "id": binding[1], "model": known[0], "variant": known[1]}
        node = yaml.compose(raw).value[0]
        field = next((v for k, v in node.value if k.value == "execution"), None)
        if field is not None:
            replacement = raw[:field.start_mark.index] + json.dumps(value, ensure_ascii=False) + raw[field.end_mark.index:]
        else:
            match = re.search(r"^([ \t]+)opencode_session_id:[^\n]*", raw, re.M)
            if not match:
                raise RegistryError("A bound row has no locatable execution or session-id field")
            replacement = raw[:match.end()] + "\n" + match[1] + "execution: " + json.dumps(value) + raw[match.end():]
        await _edit(wf, program, raw, replacement)
        changed.append(int(row["number"]))
    return changed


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
    from oc_common import WorkflowyHTTP
    mutating = args.command in ("activate", "compact", "close", "register") or (
        args.command == "state" and getattr(args, "apply", False))
    if mutating:
        from conductor_fence import require_conductor_hold
        require_conductor_hold(args.program)   # a retired Conductor changes no program's registry
    async with WorkflowyHTTP() as wf:
        if args.command == "read":
            _, note = await wf.read_note(args.program)
            interface, rows = await read_registry(wf, note, history=not args.live)
            return format_read_result(interface, rows, number=args.number, show_all=getattr(args, "all", False))
        if args.command == "activate":
            return await activate(wf, args.program, args.number)
        if args.command == "state":
            return await state_pointer(wf, args.program, target=args.target, apply=args.apply)
        if args.command == "snapshot":
            from oc_view_story import gather_program
            folder = Path(args.output)
            folder.mkdir(parents=True, exist_ok=True)
            _, note = await wf.read_note(args.program)
            _, rows = await read_registry(wf, note, cache=False)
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
        models = await fill_live_models(wf, args.program) if getattr(args, "fill_models", False) else []
        result = await move_closed_rows(wf, args.program,
                                        close_numbers=([args.number] if args.command == "close" else []),
                                        report=getattr(args, "report", None), reason=getattr(args, "reason", None))
        if models:
            result["model_rows"] = models
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("read", "compact", "close", "register", "activate", "snapshot", "state"):
        child = commands.add_parser(command)
        child.add_argument("program")
        if command == "state":
            child.add_argument("--target", help="the root child titled ⚙️ ConductorState · (default: the one there is)")
            child.add_argument("--apply", action="store_true", help="write the pointer (default: show the change)")
        elif command == "read":
            child.add_argument("--live", action="store_true", help="read root rows only; skip the closed archive")
            child.add_argument("--number", type=int, help="return only this numbered session row")
            child.add_argument("--all", action="store_true",
                               help=f"include every closed row (default: live plus newest {DEFAULT_CLOSED_LIMIT} closed)")
        elif command == "activate":
            child.add_argument("--number", type=int, required=True)
        elif command == "snapshot":
            child.add_argument("--output", required=True)
        elif command == "compact":
            child.add_argument("--fill-models", action="store_true",
                               help="copy known model and variant facts onto surviving live rows before migration")
        elif command == "close":
            child.add_argument("--number", type=int, required=True)
            child.add_argument("--report")
            prose_flag(child, "--reason", help="a short note beside the closed row's state")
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
