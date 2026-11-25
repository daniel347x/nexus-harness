"""One Conductor registry: live root rows and an untagged writable archive fixture.

Use ``oc.sh registry read|compact|close|register|activate|state PROGRAM``. ``state`` writes the root's
program_interface.state pointer to its one ConductorState (MasterSpec §9.2; --apply). Closed rows are copied
and read back before their exact source spans are removed. Repeating an interrupted
move adopts the existing fixture and converges without duplicating a row. Readers
merge by number, with a still-present root row winning during that copy/delete seam.
The source note strings are never hydrated or reformatted by a reader.
"""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import re
import textwrap
import threading

import yaml
from yaml.nodes import MappingNode, SequenceNode

ARCHIVE_KEY = "conductor_sessions_archive"
ARCHIVE_TITLE = "🗃️ Conductor sessions archive"
POINTER = "sessions_archive"
VERSION = "sessions_archive_version"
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


def archive_rows(note):
    from oc_view import extract_yaml_block
    try:
        block = yaml.safe_load(note or "")
    except yaml.YAMLError:
        block = None
    if not isinstance(block, dict) or ARCHIVE_KEY not in block:
        block = extract_yaml_block(note or "", ARCHIVE_KEY)
    value = (block or {}).get(ARCHIVE_KEY)
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise RegistryError("The Conductor sessions archive has no readable version 1 record")
    rows = value.get("sessions") or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RegistryError("The Conductor sessions archive has an unreadable sessions list")
    return rows


def _numbers(rows):
    numbers = [int(row["number"]) for row in rows]
    if len(numbers) != len(set(numbers)):
        raise RegistryError("The registry contains duplicate session numbers")
    return numbers


def merged_registry(note, archive_note=None):
    """Pure full-registry projection. Root duplicates win until the move finishes."""
    interface, live = live_registry(note)
    if interface is None:
        return None, []
    history = archive_rows(archive_note) if archive_note is not None else []
    return merge_rows(interface, history)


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
    """Resolve history from an already-read complete subtree, without more I/O."""
    key = _key(interface or {})
    if not key:
        return interface
    return merge_rows(interface, archive_rows(archive_from_inventory(interface, rows)))[0]


def archive_from_inventory(interface, rows):
    """Exact handle resolution of the archive note in a complete row inventory."""
    key = _key(interface or {})
    from oc_archive_inventory import HandleIndex
    index = HandleIndex(rows)
    candidates = index.candidates(key[0])
    if len(candidates) != 1:
        raise RegistryError(f"Registry archive {key[0]} is not uniquely present in the complete inventory")
    return index.rows[next(iter(candidates))].get("note") or ""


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
#   id=oc-registry@state_record,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=MasterSpec §9.2, the one ConductorState every reader takes: the root's program_interface.state pointer resolved among the program's rows, else the one root child titled ⚙️ ConductorState ·. A pointer that resolves to no single node, two titled children, or a state that does not parse is an error naming the node; no reader falls through to another page.,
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
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=oc.sh registry state "[ap:PROG]" [--target H] [--apply] (C4, for B1): writes program_interface.state into an existing root through node.edit with exact readback. Refuses unless the target is a direct root child titled ⚙️ ConductorState ·, and when two children carry that title; changes nothing else in the root note (sessions registry, policy and quick_history blocks). Dry run by default.,
# ]
async def state_pointer(wf, program, *, target=None, apply=False):
    """{'program', 'target', 'before', 'changed', 'applied'}; a refusal raises RegistryError."""
    from oc_archive_inventory import HandleIndex, inventory_row, title
    from oc_common import note_json
    reply = note_json(await wf.call("node", "scry", {"root_handle": program, "depth": 1, "allow_anchor_dock": True,
                                                     "size_limit": 0}))
    if not reply or reply.get("success") is False or not isinstance(reply.get("root"), dict):
        raise RegistryError(f"refused: the root {program} could not be read: {str(reply)[:200]}")
    root_id = reply["root"].get("id")
    children = [inventory_row({**child, "parent_id": root_id, "note": None}) for child in reply.get("children") or []
                if isinstance(child, dict)]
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
#   slice_labels=opc-basic,opc-boom,opc-claude-seats,
#   kind=ast,
#   comment=The shared full or live-only Conductor registry reader; resolves exact inventory handles before archive I/O, loads history only on demand, caches by root-published revision, preserves numeric order and root-authoritative copies, and reports unavailable history rather than returning a partial registry.,
# ]
async def read_registry(wf, note, *, history=True, cache=True, inventory=None):
    """Full or live-only registry, using a supplied inventory before any archive I/O."""
    interface, rows = live_registry(note)
    key = _key(interface or {}) if history else None
    if not key:
        return interface, rows
    saved = None
    if inventory is not None:
        try:
            saved = archive_from_inventory(interface, inventory)
        except RegistryError:
            pass
    if saved is None:
        with _cache_lock:
            saved = _cache.get(key) if cache else None
    if saved is None:
        try:
            _, saved = await wf.read_note(key[0])
            archive_rows(saved)
        except Exception as error:
            raise RegistryError(f"Cannot read registry history at {key[0]}: {error}") from error
    archive_rows(saved)
    if cache:
        with _cache_lock:
            for old in list(_cache):
                if old[0] == key[0]:
                    del _cache[old]
            _cache[key] = saved
    return merged_registry(note, saved)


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
        return merged_registry(note, saved)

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
    """Adopt a linked fixture, including a fixture left unlinked by an interrupted create."""
    from oc_common import note_json
    interface, _ = live_registry(note)
    key = _key(interface or {})
    if key:
        handle = key[0]
        _, archive = await wf.read_note(handle)
        archive_rows(archive)
        return handle, archive, note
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
            "parent_handle": program, "name": ARCHIVE_TITLE, "content": archive, "ap_id": "auto"}))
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
    return handle, archive, note.replace(old, new, 1)


async def _publish_rows(wf, handle, archive, records):
    """Write closed rows in row-boundary chunks, then verify the complete ordered set."""
    old, indent, existing = sessions_block(archive, archive=True)
    have = {int(row["number"]): (row, raw) for row, raw in existing}
    for row, raw in records:
        number = int(row["number"])
        if number in have and have[number][0] != row:
            # A source row may have gained its final report during a failed move.
            prior = {key: value for key, value in have[number][0].items() if key not in ("state", "report")}
            current = {key: value for key, value in row.items() if key not in ("state", "report")}
            if prior != current:
                raise RegistryError(f"Session -{number:03d} differs between the root and archive; neither row was removed")
            before = have[number][1]
            after = _row_text(raw, re.match(r"\s*", before).group())
            await _edit(wf, handle, before, after)
            archive = archive.replace(before, after, 1)
        have[number] = (row, raw)
    wanted = [have[number] for number in sorted(have)]
    old, indent, existing = sessions_block(archive, archive=True)
    existing_numbers = [int(row["number"]) for row, _ in existing]
    if existing_numbers and existing_numbers != sorted(existing_numbers):
        raise RegistryError("The archive's rows are not in numeric order")
    pending = [(row, raw) for row, raw in wanted if int(row["number"]) not in existing_numbers]
    from oc_common import note_json
    while pending:
        _, current = await wf.read_note(handle)
        old, indent, present = sessions_block(current, archive=True)
        later = next(((row, raw) for row, raw in present
                      if int(row["number"]) > int(pending[0][0]["number"])), None)
        if later:
            # A delayed close inserts before the next row, without rewriting history.
            row, raw = pending.pop(0)
            await _edit(wf, handle, later[1], _row_text(raw, indent + "  ") + "\n" + later[1])
            continue
        chunk, size = [], 0
        while pending and (not chunk or size + len(pending[0][1]) < 60000):
            item = pending.pop(0)
            chunk.append(item)
            size += len(item[1])
        if not present:
            await _edit(wf, handle, old, _session_text(indent, chunk))
            continue
        addition = "\n".join(_row_text(raw, indent + "  ") for _, raw in chunk)
        separator = "" if current.endswith("\n") else "\n"
        reply = note_json(await wf.call("node", "append_note", {
            "node_handle": handle, "text": addition, "separator": separator}))
        if not reply or reply.get("success") is False:
            raise RegistryError(f"Registry append at {handle} was not acknowledged: {reply}")
        _, after = await wf.read_note(handle)
        if after != current + separator + addition:
            raise RegistryError(f"Registry append at {handle} did not read back exactly")
    _, saved = await wf.read_note(handle)
    if archive_rows(saved) != [row for row, _ in wanted]:
        raise RegistryError(f"Registry archive {handle} does not contain the exact ordered rows")
    return saved


# @beacon[
#   id=oc-registry@move_closed_rows,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Moves closed Conductor rows to one untagged writable fixture with exact row comments intact; archive acknowledgement and readback precede targeted root removal, interrupted copies converge by number, and the full reader retains numeric history.,
# ]
async def move_closed_rows(wf, program, *, close_numbers=(), report=None, reason=None, close_all=False):
    """Close selected rows and compact all already-closed rows; never infer closure from idle."""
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
            _, history_note = await wf.read_note(key[0])
            _, _, history = sessions_block(history_note, archive=True)
            for row, raw in history:
                if int(row["number"]) in requested and int(row["number"]) not in _numbers(live) and row.get("report") != report:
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
    handle, archive, _ = await _archive(wf, program, note)
    saved = await _publish_rows(wf, handle, archive, moving)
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
    _, combined = merged_registry(final, saved)
    if combined != [expected[number] for number in sorted(expected)]:
        raise RegistryError("The full registry changed during the move; inspect both notes")
    with _cache_lock:
        _cache[(str(handle), version)] = saved
    return {"moved": [int(row["number"]) for row, _ in moving], "archive": handle, "live": len(retained),
            "rows": len(combined)}


async def register(wf, program, *, session_id=None, authority, action="resume", human_present=True, briefs=(),
                   model=None, variant=None):
    """The manual startup path: allocate from full history, append one live row."""
    from oc_launch import compose_row
    await move_closed_rows(wf, program)
    _, note = await wf.read_note(program)
    _, rows = await read_registry(wf, note)
    number = max((int(row["number"]) for row in rows), default=0) + 1
    old, indent, records = sessions_block(note)
    raw = compose_row(number, action, human_present, authority, list(briefs), indent + "  ").rstrip()
    row = yaml.safe_load(raw)[0]
    if session_id:
        execution = {"backend": "claude" if session_id.startswith("cc-") else "opencode", "id": session_id}
        if model:
            execution.update(model=model, variant=variant)
        if session_id.startswith("cc-"):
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
        _, archived = await wf.read_note(key[0])
        _, _, history = sessions_block(archived, archive=True)
        found = next(((row, raw) for row, raw in history if int(row["number"]) == int(number)), None)
        if not found:
            raise RegistryError(f"Session -{int(number):03d} is not in the registry")
        records.append(_changed_row(*found, state="running"))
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


async def run(args):
    from oc_common import WorkflowyHTTP
    async with WorkflowyHTTP() as wf:
        if args.command == "read":
            _, note = await wf.read_note(args.program)
            interface, rows = await read_registry(wf, note, history=not args.live)
            if args.number is not None:
                rows = [row for row in rows if int(row["number"]) == args.number]
                interface = {**interface, "sessions": rows} if interface is not None else None
            return {"program_interface": interface, "sessions": rows}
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
            child.add_argument("--live", action="store_true")
            child.add_argument("--number", type=int)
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
            child.add_argument("--reason")
        elif command == "register":
            child.add_argument("--session-id")
            child.add_argument("--authority", required=True)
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
