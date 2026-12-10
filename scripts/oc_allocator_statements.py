"""The allocator's only Workflowy reader and correction writer (slow path).

Use ``oc.sh allocator_statements read | settings | pin | never | hold | set | publish``.
``publish --file PATH`` publishes a cockpit note (``-`` reads stdin), so a $ or backtick in it stays literal.
The shared Workflowy client and block reader remain the authorities. YAML node
marks are used only to edit the selected block without reformatting its other
keys, comments, or the rest of Dan's note.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

import yaml
from yaml.nodes import MappingNode, SequenceNode
from yaml.tokens import FlowEntryToken
from yaml.events import AliasEvent, MappingStartEvent, MappingEndEvent, SequenceStartEvent, SequenceEndEvent, ScalarEvent

from oc_common import Workflowy, extract_yaml_block, read_text_source
from oc_view_research import company_facing
from oc_allocator_compile import LANGUAGE, SeatCatalog, care_value, state_dir, _jsonable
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
    if settings is not None:
        return settings
    return json.loads((state_dir() / "settings.json").read_text(encoding="utf-8"))


# @beacon[
#   id=oc-allocator-statements@settings,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Atomically saves the ladders and queue handles in the allocator state directory and preserves the cockpit handle unless Dan supplies another; never configures a page on his behalf.,
# ]
def settings(ladders, queue, cockpit_node=None):
    """Save only the statement handles Dan supplied, with no Workflowy call."""
    result = {"ladders": ladders, "queue": queue}
    if cockpit_node is not None:
        result["cockpit_node"] = cockpit_node
    else:
        try:
            previous = _settings()
            if "cockpit_node" in previous:
                result["cockpit_node"] = previous["cockpit_node"]
        except (OSError, ValueError):
            pass
    _atomic_json(state_dir() / "settings.json", result)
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
    """Every tenure of one program, newest first, drained from Room.tenures page by page; never an archive."""
    from engine.room import Room
    room = Room.open()
    try:
        rows, cursor, seen = [], None, []
        while True:
            answer = room.tenures(program, limit=100, cursor=cursor, index_only=True)
            if answer.get("error") and not answer.get("ok"):
                raise RuntimeError((answer["error"] or {}).get("message") or "the tenure rows are unreadable")
            rows.extend(_tenure_row(item) for item in (answer.get("items") or []))
            if not answer.get("has_more"):
                return rows
            cursor = answer.get("next_cursor")
            if not cursor or cursor in seen:
                raise RuntimeError("tenure pagination made no progress")
            seen.append(cursor)
    finally:
        room.store.close()


# @beacon[
#   id=oc-allocator-statements@program,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads policy cast demand and every program tenure from Room.tenures (newest first) while the running observation proceeds; the newest tenure's recorded model/variant is the Conductor model, and an observed running row supplies it only when no tenure recorded one.,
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
    policy_block = extract_yaml_block(note, "policy") or {}
    policy = policy_block.get("policy") or {}
    interface = (extract_yaml_block(note, "program_interface") or {}).get("program_interface") or {}
    sessions = _room_tenures(root)
    result = {"title": title, "policy": policy, "policy_present": bool(policy_block), "cast": [],
              "conductor_model": policy.get("conductor_model"), "company_facing": company_facing(root)}
    if policy.get("profile") == "quick":
        worker = policy.get("worker")
        if worker:
            result["cast"].append({"role": "quick worker", **(worker if isinstance(worker, dict) else {"agent": worker})})
    else:
        pointer = ((interface.get("seed") or {}).get("stage_configuration") or {}).get("handle")
        if pointer:
            candidates = [pointer]
        else:
            children = await wf.children(root)
            candidates = [child["uuid"] for child in children
                          if "stageconfiguration" in re.sub(r"[\s_]", "", child.get("name", "")).casefold()]
        for candidate in candidates:
            _, child_note = await wf.read_note(candidate)
            stage = (extract_yaml_block(child_note, "stage_configuration") or {}).get("stage_configuration")
            if stage is not None:
                result["cast"] = stage.get("cast") or []
                if "demand" in stage:
                    result["demand"] = {"source": "stage_configuration", "section": stage["demand"]}
                break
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


# @beacon[
#   id=oc-allocator-statements@read,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads every statement and optional demand home with the shared client while an optional running task proceeds independently; only a complete read replaces the last-good statements.,
# ]
async def read(wf, configured=None, *, now=None, out=None, running=None):
    """§6.5.1, with last-good retention on any failed read.

    ``wf`` is injected for tests; the command alone opens the shared client.
    A missing cast is represented honestly, for cast or running-session priors.
    The optional running observation comes through the existing launcher and
    may be an in-progress task while note reads proceed.
    A declared StageConfiguration handle is read directly, never found by title.
    Extra YAML scalar types are recorded as JSON data rather than rejected.
    Demand rides in root policy and rootless queue entries; _program adds only
    a present StageConfiguration section. Unreadable demand never fails a read.
    """
    configured = _settings(configured)
    _, ladders_note = await wf.read_note(configured["ladders"])
    ladders = _required(ladders_note, "seat_ladders", configured["ladders"])
    _, queue_note = await wf.read_note(configured["queue"])
    queue = _required(queue_note, "allocator_queue", configured["queue"])
    entries = queue["allocator_queue"] or []
    programs = {}
    for entry in entries:
        root = entry.get("program")
        if root and root not in programs:
            programs[root] = await _program(wf, root, running)
    result = _jsonable({
        "schema": "allocator-statements/1", "read_at": time.time() if now is None else now,
        "ladders": {"handle": configured["ladders"], "block": ladders},
        "queue": {"handle": configured["queue"], "entries": entries},
        "programs": programs, "errors": [],
    })
    _atomic_json(state_dir() / "statements.json", result)
    if out is not None and Path(out).resolve() != (state_dir() / "statements.json").resolve():
        _atomic_json(out, result)
    return result


def _selected_block(note, key):
    """Locate the unique source fence selected by the shared semantic reader."""
    parsed = extract_yaml_block(note, key)
    if parsed is None:
        return None
    matches = []
    for match in re.finditer(r"```(?:yaml|yml)?\s*\n(.*?)```", note, re.S):
        body = match.group(1)
        try:
            if yaml.safe_load(body) == parsed:
                matches.append((match.group(0), body))
        except yaml.YAMLError:
            continue
    if len(matches) != 1 or note.count(matches[0][0]) != 1:
        raise ValueError(f"{key}: the selected fenced block is not present exactly once; nothing changed")
    return matches[0]


def _pair(node, key):
    if isinstance(node, MappingNode):
        return next(((index, k, v) for index, (k, v) in enumerate(node.value) if k.value == str(key)), None)
    return None


def _node(document, path):
    current = document
    for key in path:
        pair = _pair(current, key)
        if pair is None:
            return None
        current = pair[2]
    return current


def _inline(value):
    return yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=10**9,
                          allow_unicode=True).removesuffix("...\n").strip()


def _line_start(text, index):
    return text.rfind("\n", 0, index) + 1


def _line_end(text, index):
    end = text.find("\n", index)
    return len(text) if end < 0 else end + 1


def _flow_range(body, values, index):
    """Delete one flow member and its comma, retaining every other member."""
    first, last = values[index]
    start, end = first.start_mark.index, last.end_mark.index
    if len(values) > 1:
        left = values[index - 1][1].end_mark.index if index else end
        right = values[index + 1][0].start_mark.index if index + 1 < len(values) else start
        commas = [t.start_mark.index for t in yaml.scan(body) if isinstance(t, FlowEntryToken)]
        if index + 1 < len(values):
            comma = next(c for c in commas if end <= c < right)
            end = comma + 1
            while end < right and body[end] in " \t":
                end += 1
        else:
            start = next(c for c in reversed(commas) if left <= c < start)
    return start, end


def _remove_pair(body, parent, index):
    key, value = parent.value[index]
    if parent.flow_style:
        start, end = _flow_range(body, parent.value, index)
    else:
        start = _line_start(body, key.start_mark.index)
        end = value.end_mark.index
        end = _line_start(body, end) if value.end_mark.column == key.start_mark.column else _line_end(body, end)
    return body[:start] + body[end:]


def _local_alias(body, path, *, descendants=False):
    """Edit an alias occurrence locally rather than its anchor elsewhere."""
    events = iter(yaml.parse(body))
    aliases = []

    def visit(event, route):
        if isinstance(event, AliasEvent):
            if route == path[:len(route)] or descendants and path == route[:len(path)]:
                aliases.append((route, event.start_mark.index, event.end_mark.index))
        elif isinstance(event, MappingStartEvent):
            key = next(events)
            while not isinstance(key, MappingEndEvent):
                child = next(events)
                visit(child, [*route, key.value] if isinstance(key, ScalarEvent) else route)
                key = next(events)
        elif isinstance(event, SequenceStartEvent):
            index, item = 0, next(events)
            while not isinstance(item, SequenceEndEvent):
                visit(item, [*route, index])
                index, item = index + 1, next(events)

    for event in events:
        if isinstance(event, MappingStartEvent):
            visit(event, [])
            break
    if not aliases:
        return body
    parsed = yaml.safe_load(body)
    for route, start, end in reversed(aliases):
        value = parsed
        for key in route:
            value = value[key]
        body = body[:start] + _inline(value) + body[end:]
    return body


def _edit_path(body, path, value=None, *, remove=False):
    if remove and _node(yaml.compose(body), path) is None:
        return body
    body = _local_alias(body, path)
    document = yaml.compose(body)
    parent = document
    for depth, key in enumerate(path):
        pair = _pair(parent, key)
        last = depth == len(path) - 1
        if pair and last:
            index, _, old = pair
            if remove:
                return _remove_pair(body, parent, index)
            prefix = " " if old.start_mark.index and body[old.start_mark.index - 1] == ":" else ""
            return body[:old.start_mark.index] + prefix + _inline(value) + body[old.end_mark.index:]
        if pair and isinstance(pair[2], MappingNode):
            parent = pair[2]
            continue
        if remove:
            return body
        nested = value
        for child in reversed(path[depth + 1:]):
            nested = {child: nested}
        if pair:
            old = pair[2]
            prefix = " " if old.start_mark.index and body[old.start_mark.index - 1] == ":" else ""
            return body[:old.start_mark.index] + prefix + _inline(nested) + body[old.end_mark.index:]
        if not isinstance(parent, MappingNode):
            raise ValueError(f"{'.'.join(path[:depth])}: not a YAML mapping")
        if parent.flow_style:
            at = parent.end_mark.index - 1
            insert = (", " if parent.value else "") + f"{_inline(key)}: {_inline(nested)}"
        else:
            at = _line_start(body, parent.end_mark.index)
            if at < parent.start_mark.index:
                at = parent.end_mark.index
            indent = parent.start_mark.column
            text = yaml.safe_dump({key: nested}, sort_keys=False, allow_unicode=True)
            insert = "".join(" " * indent + line if line.strip() else line for line in text.splitlines(True))
            if at and body[at - 1] != "\n":
                insert = "\n" + insert
        return body[:at] + insert + body[at:]
    return body


def _acknowledged(answer, handle):
    metadata = json.loads(answer) if isinstance(answer, str) else answer
    if isinstance(metadata, dict) and (metadata.get("success") is False or metadata.get("error")
                                       or metadata.get("edits_applied") == 0):
        raise RuntimeError(f"{handle}: write was not applied: {answer}")


async def _write_block(wf, handle, key, change, create=None):
    _, note = await wf.read_note(handle)
    selected = _selected_block(note, key)
    if selected is None:
        if create is None:
            return False
        # The absence case is a minimal new block, not a rewrite of Dan's note.
        block = "```yaml\n" + yaml.safe_dump(create, sort_keys=False, allow_unicode=True) + "```"
        trailing_newlines = len(note) - len(note.rstrip("\n"))
        separator = "\n" * max(0, 2 - trailing_newlines)
        answer = await wf.call("node", "append_note", {"node_handle": handle, "text": block, "separator": separator})
        _acknowledged(answer, handle)
        return True
    old, body = selected
    changed = change(body)
    if changed == body:
        return False
    new = old.replace(body, changed, 1)
    answer = await wf.call("node", "edit", {"node_handle": handle, "note_search": old,
                                            "note_replace": new, "diff": "none"})
    # The SDK returns JSON for diff=none. A reported search miss is not success.
    _acknowledged(answer, handle)
    return True


# @beacon[
#   id=oc-allocator-statements@pin,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Pins one program ladder or role by changing only its policy exception care key; off removes that key without reformatting its siblings.,
# ]
async def pin(wf, program, ladder, *, off=False):
    path = ["policy", "exceptions", ladder, "care"]
    return await _write_block(wf, program, "policy",
                              lambda body: _edit_path(body, path, "strict", remove=off),
                              None if off else {"policy": {"exceptions": {ladder: {"care": "strict"}}}})


# @beacon[
#   id=oc-allocator-statements@hold,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Changes or removes only a program's policy.hold_lines key and leaves every other note byte intact.,
# ]
async def hold(wf, program, lines):
    off = lines == "off"
    value = None if off else int(lines)
    return await _write_block(wf, program, "policy",
                              lambda body: _edit_path(body, ["policy", "hold_lines"], value, remove=off),
                              None if off else {"policy": {"hold_lines": value}})


# @beacon[
#   id=oc-allocator-statements@set,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Changes only a program's class or care key using the shared language and a source-preserving YAML edit with no confirmation.,
# ]
async def set(wf, program, key, value):
    if key == "care":
        if isinstance(value, str) and value.isdecimal():
            value = int(value)
        care_value(value)
    elif key == "class":
        if value not in LANGUAGE["classes"]:
            raise ValueError("class: use critical, important, ordinary, or background")
    else:
        raise ValueError("set: choose class or care")
    return await _write_block(wf, program, "policy",
                              lambda body: _edit_path(body, ["policy", key], value),
                              {"policy": {key: value}})


def _remove_seat(body, path, targets, catalog):
    def matches(value):
        return value in targets or bool(targets.intersection(r["seat"] for r in catalog.resolve(value)))

    def contains(node):
        if not isinstance(node, MappingNode):
            return False
        for key, value in node.value:
            if key.value in LANGUAGE["tiers"] and isinstance(value, SequenceNode):
                if any(matches(item.value) for item in value.value):
                    return True
            if key.value == "ratings" and isinstance(value, MappingNode):
                if any(matches(seat.value) for seat, _ in value.value):
                    return True
            if key.value == "company_facing" and contains(value):
                return True
        return False

    if not contains(_node(yaml.compose(body), path)):
        return body
    body = _local_alias(body, path, descendants=True)
    node = _node(yaml.compose(body), path)
    if not isinstance(node, MappingNode):
        return body
    for index, (key, value) in reversed(list(enumerate(node.value))):
        if key.value in LANGUAGE["tiers"] and isinstance(value, SequenceNode):
            for item_index in reversed(range(len(value.value))):
                current = _node(yaml.compose(body), [*path, key.value])
                item = current.value[item_index]
                canonical = {r["seat"] for r in catalog.resolve(item.value)}
                if item.value not in targets and not canonical.intersection(targets):
                    continue
                if current.flow_style:
                    entries = [(entry, entry) for entry in current.value]
                    start, end = _flow_range(body, entries, item_index)
                else:
                    start, end = _line_start(body, item.start_mark.index), _line_end(body, item.end_mark.index)
                body = body[:start] + body[end:]
        elif key.value == "ratings" and isinstance(value, MappingNode):
            for rating_index in reversed(range(len(value.value))):
                current = _node(yaml.compose(body), [*path, "ratings"])
                seat, _ = current.value[rating_index]
                canonical = {r["seat"] for r in catalog.resolve(seat.value)}
                if seat.value in targets or canonical.intersection(targets):
                    body = _remove_pair(body, current, rating_index)
        elif key.value == "company_facing":
            body = _remove_seat(body, [*path, "company_facing"], targets, catalog)
    return body


# @beacon[
#   id=oc-allocator-statements@never,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Removes a named seat from exactly the requested page ladder group or role including ratings and company-facing tiers; preserves other entries comments and note bytes.,
# ]
async def never(wf, seat, target, configured=None, *, agents_dir=AGENTS_DIR):
    handle = _settings(configured)["ladders"]
    catalog = SeatCatalog(agents_dir)
    targets = {seat, *(route["seat"] for route in catalog.resolve(seat))}

    def change(body):
        block = extract_yaml_block("```yaml\n" + body + "```", "seat_ladders")
        ladders = block.get("groups", {}).get(target)
        if ladders is None:
            ladders = [block.get("roles", {}).get(target, target)]
        for ladder in ladders:
            body = _remove_seat(body, ["seat_ladders", ladder], targets, catalog)
        return body

    return await _write_block(wf, handle, "seat_ladders", change)


# @beacon[
#   id=oc-allocator-statements@publish,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Publishes the supplied cockpit note (a file or - for stdin) in one note edit to the configured cockpit node; the fast path reaches this writer only through the launcher.,
# ]
async def publish(wf, file, configured=None):
    try:
        configured = _settings(configured)
    except FileNotFoundError:
        configured = {}
    handle = configured.get("cockpit_node")
    if not handle:
        raise ValueError("Allocator settings are missing cockpit_node; set it with allocator_statements settings --cockpit-node HANDLE.")
    text = read_text_source(file, strip=False, allow_empty=True)
    await wf.read_note(handle)
    answer = await wf.call("node", "edit", {"node_handle": handle, "note": text, "diff": "none"})
    _acknowledged(answer, handle)
    return handle


async def _run(args):
    """Run one command; overlap the fresh running read with statement note I/O."""
    if args.verb == "settings":
        settings(args.ladders, args.queue, args.cockpit_node)
        print("Allocator settings saved.")
        return 0
    if args.verb == "publish":
        try:
            configured = _settings()
        except FileNotFoundError:
            configured = {}
        if not configured.get("cockpit_node"):
            raise ValueError("Allocator settings are missing cockpit_node; set it with allocator_statements settings --cockpit-node HANDLE.")
    async with Workflowy() as wf:
        if args.verb == "publish":
            handle = await publish(wf, args.file)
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
#   comment=The slow-path statements command dispatches reads settings four exact-key corrections and cockpit publication through the existing Workflowy client. Publication's file or stdin uses the shared literal reader; all verbs answer help without opening a client.,
# ]
def main(argv=None):
    """Dispatch the slow-path statement commands through the one shared client."""
    parser = argparse.ArgumentParser(prog="oc.sh allocator_statements", description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    read_parser = verbs.add_parser("read", help="read and atomically save the last good statements")
    read_parser.add_argument("--out")
    settings_parser = verbs.add_parser("settings", help="save the handles Dan chose")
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
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except (OSError, ValueError, KeyError, RuntimeError, yaml.YAMLError) as error:
        print(f"allocator_statements: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
