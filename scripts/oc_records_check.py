#!/usr/bin/env python3
"""Do a program's records parse? Every YAML error, with its note line and the exact repair. Read-only.

    oc.sh records_check "[ap:PROG]"            the root note's blocks (program_interface, policy/quick_state …) and
                                               its live ConductorState (MasterSpec §9.2: the root's
                                               program_interface.state pointer, else the one root child titled
                                               `⚙️ ConductorState ·`); prints the pointer and whether it resolves
    oc.sh records_check "[ap:PROG]" --note H   also any other note, by handle (repeatable)
    oc.sh records_check … --json               the same as one JSON object

Each error says where (the node, its note line), why, and the repair as exact old → new text, small and unique in
that note, for one targeted node.edit search/replace. A YAML parser stops at its first error, so the check applies
each known repair in memory (never written) and parses again, to list every error the same repair round must fix;
an unknown problem ends the list ("fix it and run this again"). Exit 0 every block parses · 1 something does not ·
2 the records could not be read. The daily archive's held programs name this check; anyone (the Manager, a Conductor) may run
it at any time.

A root's `program_pause` block (Dan's pause record, spec [ap:2UPBBM] §5.1; written only by `oc.sh pause`) is held to
its own rules too, strictly: exactly one block, fenced yaml; only its eight fields; paused_at a UTC time (ISO 8601,
…Z, whole seconds); by Dan; via app:desktop, app:phone or cli; why one line or null; ref one quoted handle or null;
unpaused_at, unpaused_by and unpaused_via all null or all set (by Dan, through a door, not before paused_at). Each
error names its fix. Whatever makes Program Core read the block as unreadable (`engine.meta.rules.pause_record`: the
program's status then reads UNKNOWN) is always listed here.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys

FENCE = re.compile(r"```(?:yaml|yml)?[ \t]*\n(.*?)```", re.S)
VALID_ESCAPES = set('0abtnvfre "/\\N_LPxuU\t')
MAX_ERRORS = 25
PAUSE_LINE = re.compile(r"^program_pause[ \t]*:", re.M)    # the line Program Core counts (rules.pause_record)
PAUSE_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
PAUSE_VIAS = ("app:desktop", "app:phone", "cli")
PAUSE_LIFT = ("unpaused_at", "unpaused_by", "unpaused_via")


def fix_escapes(text):
    """Double each backslash that starts an escape YAML refuses inside a double-quoted value (\\w → \\\\w)."""
    out, i, inside = [], 0, False
    while i < len(text):
        ch = text[i]
        if ch == '"':
            inside = not inside
        elif ch == "\\" and inside:
            following = text[i + 1:i + 2]
            if following and following in VALID_ESCAPES:
                out.append(text[i:i + 2])
                i += 2
                continue
            out.append("\\\\")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def fix_apostrophes(text):
    """Double each apostrophe inside a one-line single-quoted value (it's → it''s); None when the line is not one."""
    stripped = text.rstrip()
    match = re.match(r"^(\s*(?:-\s+)?(?:[^\s'\"#][^:]*?:\s+)?)'(.*)'$", stripped)
    if not match:
        return None
    body = match.group(2).replace("''", "'")
    return match.group(1) + "'" + body.replace("'", "''") + "'" + text[len(stripped):]


def known_repair(text, error, mark=None):
    """(fixed line, cause, how) from PyYAML's typed exception class, problem_mark and line syntax, never problem text."""
    import yaml
    if mark is None and isinstance(error, yaml.YAMLError):
        mark = getattr(error, "problem_mark", None)
    if isinstance(error, yaml.scanner.ScannerError):
        fixed_esc = fix_escapes(text)
        if fixed_esc != text:
            return (fixed_esc, "a backslash inside a double-quoted value (a Windows path, \\w, \\) …)",
                    "write that backslash twice (\\\\), or put the value in single quotes")
    if isinstance(error, (yaml.parser.ParserError, yaml.scanner.ScannerError)):
        fixed_apo = fix_apostrophes(text)
        if fixed_apo is not None and fixed_apo != text:
            return (fixed_apo, "an apostrophe inside a single-quoted value ends it early",
                    "write the apostrophe twice ('') inside the value, or put the value in double quotes")
    if isinstance(error, yaml.scanner.ScannerError) and mark is not None and mark.column < len(text) and text[mark.column] == ":":
        return None, "a ': ' inside an unquoted value", "put that value in quotes"
    return None, "malformed YAML", "correct that line so the block parses"


def snippet(note, old_line, new_line):
    """The smallest old → new pair around the change that occurs exactly once in the note (for node.edit)."""
    start = 0
    while start < min(len(old_line), len(new_line)) and old_line[start] == new_line[start]:
        start += 1
    end_old, end_new = len(old_line), len(new_line)
    while end_old > start and end_new > start and old_line[end_old - 1] == new_line[end_new - 1]:
        end_old, end_new = end_old - 1, end_new - 1
    for pad in (12, 24, 48, 96, 200, len(old_line)):
        a, b = max(0, start - pad), min(len(old_line), end_old + pad)
        while a > 0 and not old_line[a - 1].isspace() and start - a < pad + 30:
            a -= 1  # whole words: an edit reads as words, not fragments
        while b < len(old_line) and not old_line[b].isspace() and b - end_old < pad + 30:
            b += 1
        old = old_line[a:b]
        if note.count(old) == 1 or pad >= len(old_line):
            return old, new_line[a:b + (end_new - end_old)]
    return old_line, new_line


# @beacon[
#   id=oc-records-check@block_errors,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Every YAML error in one fenced block of a note: parse, classify from PyYAML's typed exception class and problem_mark plus the source line (never problem prose), apply the known repair in memory and parse again, so the list holds every line one repair round must fix; an unknown problem ends the list. Each error carries its note line, cause, how to fix it and exact unique old → new text.,
# ]
def block_errors(note, block_start, body):
    """[{'line', 'problem', 'cause', 'fix', 'old', 'new', 'text'}] for one block; [] when it parses."""
    import yaml
    lines, errors, offset = body.split("\n"), [], note[:block_start].count("\n")
    for _ in range(MAX_ERRORS):
        try:
            yaml.safe_load("\n".join(lines))
            return errors
        except yaml.YAMLError as error:
            mark = getattr(error, "problem_mark", None)
            problem = getattr(error, "problem", None) or str(error).splitlines()[0]
            if mark is None or mark.line >= len(lines):
                errors.append({"line": None, "problem": problem, "cause": "malformed YAML",
                               "fix": "correct the block so it parses", "old": None, "new": None, "text": ""})
                return errors
            fixed, cause, how = known_repair(lines[mark.line], error, mark)
            entry = {"line": offset + mark.line + 1, "problem": problem, "cause": cause, "fix": how,
                     "old": None, "new": None, "text": lines[mark.line].strip()[:80]}
            if fixed is not None and fixed != lines[mark.line]:
                entry["old"], entry["new"] = snippet(note, lines[mark.line], fixed)
            errors.append(entry)
            if entry["old"] is None or any(e["line"] == entry["line"] for e in errors[:-1]):
                return errors  # unknown, or a repair that did not take: fix it and run the check again
            lines[mark.line] = fixed
    return errors


def note_blocks(note, keys=None):
    """[(block key, start offset, body)] for every fenced YAML block of a note (keys: only blocks holding one)."""
    out = []
    for match in FENCE.finditer(note or ""):
        body = match.group(1)
        found = re.findall(r"^([A-Za-z_][\w]*)\s*:", body, re.M)
        if keys and not any(k in found for k in keys):
            continue
        out.append((", ".join(dict.fromkeys(found)) or "yaml", match.start(1), body))
    return out


def _pause_error(line, problem, cause, fix, text="", old=None, new=None):
    return {"line": line, "problem": problem, "cause": cause, "fix": fix, "old": old, "new": new,
            "text": (text or "").strip()[:80]}


def pause_fields(note, start, body):
    """The strict rules of a parsed program_pause block's fields (spec [ap:2UPBBM] §5.1) → errors, each with its note
    line and its fix. Times are read from the text as written (UTC, ISO 8601, …Z, whole seconds), the rest as YAML
    reads them."""
    import html
    from datetime import datetime, timezone
    import yaml
    from engine.meta import rules
    base, lines = note[:start].count("\n"), body.split("\n")
    head = next(i for i, line in enumerate(lines) if PAUSE_LINE.match(line))
    where, raw = {}, {}
    for i in range(head + 1, len(lines)):
        if lines[i][:1].strip():          # the next line at the left margin ends the mapping
            break
        m = re.match(r"[ \t]+([A-Za-z_]\w*)[ \t]*:[ \t]*(.*)$", lines[i])
        if m and m.group(1) not in where:
            where[m.group(1)] = (base + i + 1, lines[i])
            raw[m.group(1)] = html.unescape(m.group(2)).strip()
    parsed = yaml.safe_load(html.unescape(body))
    block = parsed.get("program_pause") if isinstance(parsed, dict) else None
    if not isinstance(block, dict):
        return [_pause_error(base + head + 1, "program_pause is not a mapping of its fields",
                             "the record is its eight fields beneath program_pause:",
                             "write paused_at, by, via, why, ref, unpaused_at, unpaused_by and unpaused_via beneath "
                             "it, two spaces in (`oc.sh pause` writes the block whole)", lines[head])]
    errors = []

    def said(key):
        return "missing" if block.get(key) is None else block.get(key)

    def err(key, problem, cause, fix, old=None, new=None):
        line, text = where.get(key, (base + head + 1, lines[head]))
        errors.append(_pause_error(line, problem, cause, fix, text, old, new))

    def stamp(key):
        text = raw.get(key) or ""
        if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
            text = text[1:-1]
        if not PAUSE_TIME.fullmatch(text):
            return None
        try:
            return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            return None

    when = "UTC, ISO 8601 with Z, whole seconds, quoted"
    for key in [k for k in block if k not in rules.PAUSE_KEYS]:
        err(key, f"{key}: not a field of the record", "the block holds only paused_at, by, via, why, ref, "
            "unpaused_at, unpaused_by and unpaused_via", "delete that line: the block keeps no history (Program "
            "Core's journal and the program's diary do)")
    paused = stamp("paused_at")
    if paused is None:
        err("paused_at", f"paused_at: {raw.get('paused_at') or 'missing'}", f"the pause's time is {when}",
            'write the time Dan paused it, e.g. paused_at: "2026-12-05T14:02:11Z"')
    if block.get("by") != "Dan":
        err("by", f"by: {said('by')}", "a pause is set on Dan's word only (by: Dan)",
            "write by: Dan if Dan paused it; if he did not, delete the block whole: nothing but his word pauses a "
            "program")
    if block.get("via") not in PAUSE_VIAS:
        err("via", f"via: {said('via')}", "the door is app:desktop, app:phone or cli",
            "write the door Dan's word came through")
    why = block.get("why")
    if why is not None and (not isinstance(why, str) or "\n" in why.strip()):
        err("why", f"why: {str(why)[:60]}", "why is one line of text, or null",
            "write it on one line, in double quotes, or null")
    ref = block.get("ref")
    if isinstance(ref, list) and len(ref) == 1 and isinstance(ref[0], str) and re.fullmatch(r"ap:[A-Za-z0-9]+", ref[0]):
        line = where["ref"][1]
        fixed = line.replace(f"[{ref[0]}]", f'"[{ref[0]}]"', 1)
        old, new = snippet(note, line, fixed) if fixed != line and note.count(line) == 1 else (None, None)
        err("ref", f"ref: [{ref[0]}] is not quoted, so YAML reads a list", "ref is one handle, quoted, or null",
            f'put the handle in quotes: ref: "[{ref[0]}]"', old, new)
    elif ref is not None and not (isinstance(ref, str) and re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", ref.strip())):
        err("ref", f"ref: {str(ref)[:60]}", 'ref is one handle, "[ap:…]", or null',
            "write the handle of the record of Dan's word, quoted, or null")
    lifted = [key for key in PAUSE_LIFT if block.get(key) is not None]
    if lifted and len(lifted) < len(PAUSE_LIFT):
        unset = [key for key in PAUSE_LIFT if key not in lifted]
        err(lifted[0], f"half an unpause: {', '.join(lifted)} set, {', '.join(unset)} null",
            "unpaused_at, unpaused_by and unpaused_via are set together, by an unpause",
            "if Dan unpaused it, set all three (the time in UTC with Z, unpaused_by: Dan, the door); if he did "
            "not, set all three to null. `oc.sh pause ‹program› --undo --by Dan` writes them whole")
    elif lifted:
        at = stamp("unpaused_at")
        if at is None:
            err("unpaused_at", f"unpaused_at: {raw.get('unpaused_at')}", f"the unpause's time is {when}",
                'write the time Dan unpaused it, e.g. unpaused_at: "2026-12-06T09:15:00Z"')
        elif paused is not None and at < paused:
            err("unpaused_at", f"unpaused_at {raw.get('unpaused_at')} is before paused_at {raw.get('paused_at')}",
                "an unpause follows the pause it lifts",
                "correct unpaused_at (or paused_at) to the time Dan acted, in UTC with Z")
        if block.get("unpaused_by") != "Dan":
            err("unpaused_by", f"unpaused_by: {said('unpaused_by')}", "an unpause is Dan's word only",
                "write unpaused_by: Dan if Dan unpaused it; if he did not, set the three unpaused_ fields to null")
        if block.get("unpaused_via") not in PAUSE_VIAS:
            err("unpaused_via", f"unpaused_via: {said('unpaused_via')}",
                "the door is app:desktop, app:phone or cli", "write the door Dan's word came through")
    return errors


# @beacon[
#   id=oc-records-check@pause_errors,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=U03 (2UPBBM §5.1): the program_pause block's strict check, one of the block's three parsers (with rules.pause_record and oc_pause): a second block or a program_pause line outside a fenced yaml block, then the first block's fields (pause_fields: only the eight, paused_at UTC with Z, by Dan, a door, why one line, ref one quoted handle, the three unpaused_ fields together, by Dan and not before paused_at), each error with its note line and its fix. Whatever makes Program Core read the block as unreadable is always listed. Read-only.,
# ]
def pause_errors(note, blocks, results):
    """The program_pause block's own rules over the note's fenced blocks (``note_blocks``' rows) and their YAML
    results → ({index of a block: [errors]}, [errors outside every block]): every program_pause line at the left
    margin is the record's (Program Core counts them so): one outside a fenced yaml block, and every one after the
    first, are errors; the first block's fields follow §5.1 (``pause_fields``) once it parses. Whatever makes Program
    Core's reader (``engine.meta.rules.pause_record``) call the block unreadable is always listed."""
    marks = [m.start() for m in PAUSE_LINE.finditer(note or "")]
    if not marks:
        return {}, []
    spans = [(start, start + len(body)) for _, start, body in blocks]

    def home(offset):
        return next((i for i, (a, b) in enumerate(spans) if a <= offset < b), None)

    lines = [note[:offset].count("\n") + 1 for offset in marks]
    held, loose = {}, []
    for n, (offset, line) in enumerate(zip(marks, lines)):
        text = note[offset:].partition("\n")[0]
        if home(offset) is None:
            loose.append(_pause_error(line, "a program_pause line outside a fenced yaml block",
                                      "the record is one fenced yaml block, and Program Core counts every "
                                      "program_pause line at the left margin",
                                      "delete that line, or fence the block in ```yaml … ```", text))
        elif n:
            held.setdefault(home(offset), []).append(_pause_error(
                line, f"a second program_pause block ({len(marks)} in this note, at note lines "
                      f"{', '.join(map(str, lines))})",
                "a root holds exactly one program_pause block; oc.sh pause edits it in place",
                "keep the block of Dan's latest act and delete the other(s) whole; `oc.sh pause ‹program› --status` "
                "then reads the one left", text))
    first = next((home(offset) for offset in marks if home(offset) is not None), None)
    if first is not None and not results[first]["errors"]:
        fields = pause_fields(note, blocks[first][1], blocks[first][2])
        if fields:
            held.setdefault(first, []).extend(fields)
    if not held and not loose and not any(results[i]["errors"] for i in {home(o) for o in marks} - {None}):
        from engine.meta import rules
        record = rules.pause_record(note)
        if isinstance(record, dict) and record.get("problem"):
            loose.append(_pause_error(lines[0], f"Program Core reads the program_pause block as one that "
                                                f"{record['problem']}", "Program Core's status then reads UNKNOWN",
                                      "correct the block so it reads as spec [ap:2UPBBM] §5.1 writes it",
                                      note[marks[0]:].partition("\n")[0]))
    return held, loose


def check_note(note, keys=None, *, require_interface=False):
    """Check YAML and, for a program root only, report a missing identity through the shared root reader. A
    program_pause block is held to its own rules (``pause_errors``) whenever the check reads it (no keys, or keys
    naming it): its errors join its block's, and a line outside every block is a result of its own."""
    blocks = note_blocks(note, keys)
    results = [{"block": key, "errors": block_errors(note, start, body)} for key, start, body in blocks]
    if keys is None or "program_pause" in keys:
        held, loose = pause_errors(note, blocks, results)
        for index, errors in held.items():
            results[index]["errors"].extend(errors)
        if loose:
            results.append({"block": "program_pause", "errors": loose})
    if require_interface:
        from oc_seal_status import parse_root
        problem = parse_root(note)["identity_error"]
        if problem and not any("program_interface" in r["block"] and r["errors"] for r in results):
            results.append({"block": "program_interface", "errors": [{
                "line": None, "problem": problem, "cause": "the program root has no usable identity block",
                "fix": "restore this program's program_interface block; use oc.sh quick to create new quick roots",
                "old": None, "new": None, "text": ""}]})
    return results


def summary(results):
    """One line for a hold reason: the first problem with its line, then every further line."""
    errors = [e for r in results for e in r["errors"]]
    if not errors:
        return ""
    first = errors[0]
    text = f"{first['problem']} at note line {first['line']}" + (f" ({first['text'][:60]}…)" if first["text"] else "")
    more = [str(e["line"]) for e in errors[1:]]
    return text + (f"; {len(errors)} errors in all, at note lines {first['line']}, {', '.join(more)}" if more else "")


async def program_notes(wf, handle, extra=()):
    """(name, [(label, handle, note)], state line): the root note, the live ConductorState as MasterSpec §9.2 finds
    it (the root's program_interface.state pointer, else the one root child titled `⚙️ ConductorState ·`), extra
    notes; the state line says the pointer, whether it resolves and which node it names (None when it errs)."""
    from oc_registry import state_node
    name, note = await wf.read_note(handle)
    notes = [(f"root note {handle}", handle, note)]
    try:
        peek = json.loads(await wf.call("anchor", "dock.peek", {"dock_handle": handle, "detail": "full",
                                                                "include_completed": True}))
        children = peek.get("rows") or []
    except Exception:  # noqa: BLE001 — a root that is not a Dock: check the root note and --note handles only
        children = []
    rows = [{**row, "id": row.get("uuid") or row.get("id") or row.get("ap_id"), "parent_id": handle} for row in children]
    node, pointer, source, error = state_node({"id": handle, "note": note}, rows)
    where = f"state pointer {pointer}" if pointer else "state pointer: none"
    if error:
        state = (False, f"{where}: {error}")
    elif node is None:
        state = (True, f"{where}; no root child is titled ⚙️ ConductorState ·")
    else:
        child = node.get("ap_id") or node.get("uuid") or node["id"]
        state = (True, f"{where} → resolves to {child} {node.get('title') or ''}".rstrip() if pointer else
                 f"{where}; the one root child titled ⚙️ ConductorState · is {child}")
        _, child_note = await wf.read_note(child)
        notes.append((f"ConductorState {child}", child, child_note))
    for other in extra:
        _, other_note = await wf.read_note(other)
        notes.append((f"note {other}", other, other_note))
    return name, notes, state


def render(handle, name, checked, state=None):
    name = re.sub(r"^\[name: not editable\]\s*", "", name or "").strip()
    lines, total = [f"records_check {handle} · {name[:90]}"], 0
    if state is not None:
        lines.append(("· " if state[0] else "✗ ") + state[1])
        total += 0 if state[0] else 1
    for label, results in checked:
        if not results:
            lines.append(f"· {label}: no YAML block")
        for result in results:
            errors = result["errors"]
            total += len(errors)
            if not errors:
                lines.append(f"✓ {label} ({result['block']}): parses")
                continue
            lines.append(f"✗ {label} ({result['block']}): {len(errors)} error{'s' if len(errors) > 1 else ''}")
            for e in errors:
                lines.append(f"  note line {e['line']}: {e['problem']}: {e['cause']}")
                lines.append(f"    repair: replace «{e['old']}» with «{e['new']}»" if e["old"] is not None else
                             f"    repair: {e['fix']} (then run this check again: it shows any later error)")
    lines.append("Records parse." if not total else
                 f"{total} error(s). Correct the named records (use each exact repair as a targeted node.edit, "
                 "changing nothing else), then run this check again until it says the records parse.")
    return "\n".join(lines), total


# @beacon[
#   id=oc-records-check@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only root identity and YAML check: a missing program_interface is missing not Records parse. Check the root and live ConductorState through the state pointer plus explicit notes, a program_pause block against its own rules (pause_errors); print each problem and available exact repair or named fix. Exit 0 parses with an identity block 1 missing or invalid records 2 unreadable.,
# ]
def main(argv=None):
    """Check a root's required identity and its records without writing anything."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("program", help="the program root: [ap:CORE] or a UUID")
    parser.add_argument("--note", action="append", default=[], metavar="HANDLE", help="also check this note")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    args = parser.parse_args(argv)

    async def run():
        from oc_view import Workflowy
        async with Workflowy() as wf:
            return await program_notes(wf, args.program, args.note)

    try:
        name, notes, state = asyncio.run(run())
    except Exception as error:  # noqa: BLE001
        print(f"records_check: could not read {args.program}: {' '.join(str(error).split())[:300]}", file=sys.stderr)
        return 2
    checked = [(label, check_note(note, require_interface=index == 0)) for index, (label, _, note) in enumerate(notes)]
    if args.json:
        print(json.dumps({"program": args.program, "name": name, "state": {"ok": state[0], "line": state[1]},
                          "notes": [{"label": label, "handle": handle, "blocks": results}
                                    for (label, handle, _), (_, results) in zip(notes, checked)]},
                         ensure_ascii=False, indent=1))
        total = sum(len(b["errors"]) for _, results in checked for b in results) + (0 if state[0] else 1)
    else:
        text, total = render(args.program, name, checked, state)
        print(text)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
