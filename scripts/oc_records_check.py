#!/usr/bin/env python3
"""Do a program's records parse? Every YAML error, with its note line and the exact repair. Read-only.

    oc.sh records_check "[ap:PROG]"            the root note's blocks (program_interface, policy/quick_state …) and
                                               its live ConductorState (MasterSpec §9.2: the root's
                                               program_interface.state pointer, else the one root child titled
                                               `⚙️ ConductorState ·`); prints the pointer and whether it resolves
    oc.sh records_check "[ap:PROG]" --note H   also any other note, by handle (repeatable)
    oc.sh records_check … --json               the same as one JSON object
    oc.sh records_check --sync-mirrors [PROG] [--dry-run] [--force-overwrite-mirror] [--json]
                                               refresh the one-way Workflowy mirror blocks from prog_records;
                                               a divergent external block is refused (exit 6, nothing written)

Each error says where (the node, its note line), why, and the repair as exact old → new text, small and unique in
that note, for one targeted node.edit search/replace. A YAML parser stops at its first error, so the check applies
each known repair in memory (never written) and parses again, to list every error the same repair round must fix;
an unknown problem ends the list ("fix it and run this again"). Exit 0 every block parses · 1 something does not ·
2 the records could not be read. The daily archive's held programs name this check; anyone (the Manager, a Conductor) may run
it at any time.

A root's `program_pause` block (Dan's pause record, spec [ap:2UPBBM] §5.1; written only by `oc.sh pause`) is held to
its own rules too, strictly: exactly one block, fenced yaml; only its fields; paused_at a UTC time (ISO 8601,
…Z, whole seconds); by Dan; via app:desktop, app:phone or cli; why one line or null; ref one quoted handle or null;
unpaused_at, unpaused_by and unpaused_via all null or all set (by Dan, through a door, not before paused_at); the
optional timed `until` a UTC time or epoch seconds, after paused_at. Each error names its fix. Whatever makes Program
Core read the block as unreadable (`engine.meta.rules.pause_record`: the program's status then reads UNKNOWN) is always
listed here.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys

FENCE = re.compile(r"```(?:yaml|yml)?[ \t]*\n(.*?)```", re.S)
VALID_ESCAPES = set('0abtnvfre "/\\N_LPxuU\t')
MAX_ERRORS = 25
PAUSE_LINE = re.compile(r"^program_pause[ \t]*:", re.M)    # the line Program Core counts (rules.pause_record)
PAUSE_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
PAUSE_VIAS = ("app:desktop", "app:phone", "cli")
PAUSE_LIFT = ("unpaused_at", "unpaused_by", "unpaused_via")


class MirrorDriftConflict(RuntimeError):
    """An uncaptured external Workflowy edit stands in the way of a one-way mirror write: nothing was written."""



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


def _until_epoch(raw, value):
    """A pause's optional timed expiry as epoch seconds: a UTC ISO-8601 instant (…Z or an explicit offset) or a finite
    epoch number; None when it is neither."""
    from datetime import datetime
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(float(value)) else None
    text = raw if isinstance(raw, str) else ""
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1] in "Zz" else text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.timestamp()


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
    allowed = set(rules.PAUSE_KEYS) | {"until"}   # `until` is admitted here before P7 adds it to rules.PAUSE_KEYS
    for key in [k for k in block if k not in allowed]:
        err(key, f"{key}: not a field of the record", "the block holds only paused_at, by, via, why, ref, "
            "unpaused_at, unpaused_by and unpaused_via (and the optional until)", "delete that line: the block keeps "
            "no history (Program Core's journal and the program's diary do)")
    paused = stamp("paused_at")
    if paused is None:
        err("paused_at", f"paused_at: {raw.get('paused_at') or 'missing'}", f"the pause's time is {when}",
            'write the time Dan paused it, e.g. paused_at: "2026-12-05T14:02:11Z"')
    until = block.get("until")
    if until is not None:
        until_ts = _until_epoch(raw.get("until"), until)
        if until_ts is None:
            err("until", f"until: {raw.get('until') or str(until)[:60]}",
                "until is a UTC ISO 8601 time (…Z or an explicit offset) or epoch seconds",
                'write the pause expiry as a UTC time, e.g. until: "2026-12-05T15:00:00Z", or null')
        elif paused is not None and until_ts <= paused:
            err("until", f"until {raw.get('until') or until} is not after paused_at {raw.get('paused_at')}",
                "a timed pause expires after it starts",
                "correct until (or paused_at) to the time Dan meant, in UTC with Z")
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
        problem = record.get("problem") if isinstance(record, dict) else None
        # `until` is admitted here in P3 but reaches rules.PAUSE_KEYS in P7; until then the sole interruption of
        # Program Core's reader is that name, and nothing else about it is ever ignored.
        if problem and problem != "has a key the record does not hold: until":
            loose.append(_pause_error(lines[0], f"Program Core reads the program_pause block as one that "
                                                f"{problem}", "Program Core's status then reads UNKNOWN",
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


# ----------------------------------------------------------------------------- the guarded one-way mirror repair


def mirror_edit(note: str, new_note: str) -> tuple[str, str] | None:
    """(search, replace) of ONE exact edit that turns ``note`` into ``new_note``; ('', suffix) for a pure append.

    The pair is verified (``note.count(old) == 1`` and ``note.replace(old, new, 1) == new_note``) and falls back to the
    whole note, so an edit can never splice a repeated fragment in the wrong place. None when nothing moves.
    """
    if new_note == note:
        return None
    if len(new_note) > len(note) and new_note.startswith(note):
        return "", new_note[len(note):]
    start, end_note, end_new = 0, len(note), len(new_note)
    limit = min(len(note), len(new_note))
    while start < limit and note[start] == new_note[start]:
        start += 1
    while end_note > start and end_new > start and note[end_note - 1] == new_note[end_new - 1]:
        end_note -= 1
        end_new -= 1
    old, new = note[start:end_note], new_note[start:end_new]
    if old and note.count(old) == 1 and note.replace(old, new, 1) == new_note:
        return old, new
    if note:
        return note, new_note
    return "", new_note


def _tool_error_text(answer) -> str | None:
    """The error text of one Workflowy tool reply, or None when it succeeded."""
    try:
        parsed = json.loads(answer)
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, dict) and (parsed.get("error") or parsed.get("success") is False):
        return json.dumps(parsed.get("error") or parsed, ensure_ascii=False)[:300]
    return None


async def _write_note_edit(wf, handle: str, old: str, new: str) -> None:
    """One exact search/replace edit (an append when the search is empty), fail-loud on an error reply."""
    if old:
        answer = await wf.call("node", "edit", {"node_handle": handle, "note_search": old, "note_replace": new,
                                                "diff": "none"})
    else:
        answer = await wf.call("node", "append_note", {"node_handle": handle, "text": new, "separator": ""})
    error = _tool_error_text(answer)
    if error:
        raise RuntimeError(f"Workflowy refused the mirror edit of {handle}: {error}")


def _state_stage_configuration(state_note: str | None) -> str | None:
    """The StageConfiguration handle an external ConductorState note names, canonical ``[ap:CORE]`` or None."""
    from engine.meta import rules
    from engine.meta.policy import _extract_block_status
    status, parsed = _extract_block_status(state_note or "", "conductor_state")
    if status == "ok" and isinstance(parsed, dict) and isinstance(parsed.get("conductor_state"), dict):
        return rules._ap_in(parsed["conductor_state"].get("stage_configuration"))
    return None


async def _mirror_pause(store, wf, prog, handle, root_note, pause_rec, dry_run, force):
    """One program's guarded pause mirror → (state, the note the caller may keep mirroring from)."""
    from engine.meta import islands
    from engine.prog.store import ProgRecords, pause_source_sha256
    rendered = islands.render_program_pause(pause_rec.body)
    target_sha = pause_source_sha256(rendered)
    live_sha = pause_source_sha256(root_note)
    absent_sha = pause_source_sha256("")
    last_sha = ProgRecords.mirror_digest(store, handle, "pause")
    cutover = ProgRecords.cutover_digests(store).get(handle) or {}
    if live_sha == target_sha:
        if not dry_run:
            prog.set_mirror_digest(handle, "pause", target_sha)
        return "in_sync", root_note
    external_drift = (ProgRecords.engine_typed_verified_at(store) is None and "pause_sha256" in cutover
                      and live_sha != cutover["pause_sha256"])
    unrecorded = live_sha != absent_sha and (last_sha is None or live_sha != last_sha)
    if not force and (external_drift or unrecorded):
        raise MirrorDriftConflict(
            f"{handle} program_pause on Workflowy differs from the last mirrored digest and nothing captured it; "
            "run `oc.sh room typed-migrate --verify` / `--adopt-late-external`, or pass "
            "--force-overwrite-mirror. Nothing written.")
    if dry_run:
        return "would_write", root_note
    new_note = islands.replace_fenced_island(root_note, "program_pause", rendered)
    edit = mirror_edit(root_note, new_note)
    if edit is not None:
        await _write_note_edit(wf, handle, *edit)
    prog.set_mirror_digest(handle, "pause", target_sha)
    return "written", new_note


async def _mirror_policy(store, wf, prog, handle, root_note, cfg_rec, dry_run, force):
    """One program's guarded policy mirror (StageConfiguration pointer or root `policy` island) → state string."""
    import oc_policy
    from engine.meta import islands
    from engine.prog.store import ProgRecords, policy_source_sha256
    body = cfg_rec.body
    last_sha = ProgRecords.mirror_digest(store, handle, "program_config")
    cutover = ProgRecords.cutover_digests(store).get(handle) or {}
    verified = ProgRecords.engine_typed_verified_at(store)
    if body.get("stage_config_handle"):
        state_handle, _pinned = await oc_policy._state_handle(wf, handle, root_note)
        if not state_handle:
            raise RuntimeError(f"no single ConductorState for {handle}")
        _name, state_note = await wf.read_note(state_handle)
        state_note = state_note or ""
        current_sc = _state_stage_configuration(state_note)
        current_sc_note = None
        if current_sc:                            # always the live note: the digest is of what the tree holds
            _name, current_sc_note = await wf.read_note(current_sc)
        live_sha = policy_source_sha256(root_note, state_note, current_sc, current_sc_note)
        expected = last_sha or cutover.get("policy_sha256")
        external_drift = (verified is None and "policy_sha256" in cutover
                          and live_sha != cutover["policy_sha256"])
        drift = (current_sc != body["stage_config_handle"] or external_drift
                 or (expected is not None and live_sha != expected))
        if drift and not force:
            raise MirrorDriftConflict(
                f"{handle} StageConfiguration pointer on Workflowy is not the recorded one and nothing captured the "
                "difference; run `oc.sh room typed-migrate --verify` / `--adopt-late-external`, or pass "
                "--force-overwrite-mirror. Nothing written.")
        if dry_run:
            return "would_write" if drift else "in_sync"
        edit = oc_policy._stage_configuration_edit(state_note, body["stage_config_handle"])
        new_state_note = state_note
        if edit is not None:
            old, new = edit
            if old:
                await _write_note_edit(wf, state_handle, old, new)
                new_state_note = state_note.replace(old, new, 1)
            else:
                anchor = next((line for line in state_note.splitlines(keepends=True)
                               if re.match(r"^conductor_state\s*:\s*$", line.rstrip("\r\n"))), None)
                if anchor is None:
                    raise RuntimeError(f"ConductorState {state_handle} has no conductor_state mapping")
                await _write_note_edit(wf, state_handle, anchor, anchor + new)
                new_state_note = state_note.replace(anchor, anchor + new, 1)
        if current_sc == body["stage_config_handle"] and current_sc_note is not None:
            config_note = current_sc_note
        else:
            _name, config_note = await wf.read_note(body["stage_config_handle"])
        prog.set_mirror_digest(handle, "program_config",
                               policy_source_sha256(root_note, new_state_note, body["stage_config_handle"],
                                                    config_note))
        return "in_sync" if edit is None else "written"
    rendered = islands.render_policy(body.get("policy") or {})
    new_note = islands.replace_fenced_island(root_note, "policy", rendered)
    live_sha = policy_source_sha256(root_note, None, None, None)
    target_sha = policy_source_sha256(new_note, None, None, None)
    expected = last_sha or cutover.get("policy_sha256")
    drift = live_sha != target_sha and expected is not None and live_sha != expected
    if drift and not force:
        raise MirrorDriftConflict(
            f"{handle} root policy block on Workflowy differs from the last mirrored digest and nothing captured it; "
            "run `oc.sh room typed-migrate --verify` / `--adopt-late-external`, or pass --force-overwrite-mirror. "
            "Nothing written.")
    if dry_run:
        return "would_write" if live_sha != target_sha else "in_sync"
    if live_sha != target_sha:
        edit = mirror_edit(root_note, new_note)
        if edit is not None:
            await _write_note_edit(wf, handle, *edit)
    prog.set_mirror_digest(handle, "program_config", target_sha)
    return "in_sync" if live_sha == target_sha else "written"


async def sync_mirrors(store, wf, *, program=None, dry_run=False, force_overwrite_mirror=False) -> dict:
    """Guarded one-way repair of the Workflowy mirror blocks from ``prog_records``; refuses uncaptured external drift.

    Targets the named program, or every program holding a ``pause``/``program_config`` row. Per target it holds
    ``oc_seal.program_lock``, compares the live external digest against the last mirrored digest (and the cutover
    baseline while ``engine_typed_verified_at`` is NULL) and either refreshes the mirror one-way or raises
    ``MirrorDriftConflict`` with zero SQLite and zero Workflowy writes. Never a background sync daemon.
    """
    import oc_seal
    from engine.prog.store import EngineTypedNotMigrated, ProgRecords, _canon_program
    ProgRecords.ensure(store)
    if ProgRecords.engine_typed_migrated_at(store) is None:
        raise EngineTypedNotMigrated("engine_typed cutover pending (prog_meta['engine_typed_migrated_at'] unset); "
                                     "nothing written")
    if program is not None:
        targets = [_canon_program(program)]
    else:
        rows = store.read("SELECT DISTINCT program FROM prog_records WHERE kind IN ('pause', 'program_config') "
                          "ORDER BY program ASC", ())
        targets = [row[0] for row in rows]
    prog = ProgRecords(store)
    answer = {"schema": 1, "ok": True, "dry_run": bool(dry_run), "programs": []}
    for handle in targets:
        entry = {"program": handle, "pause": "absent", "policy": "absent", "warnings": []}
        async with oc_seal.program_lock(handle[4:-1], oc_seal.LOCK_SECONDS):
            try:
                _name, root_note = await wf.read_note(handle)
            except Exception as error:  # noqa: BLE001 — an unreadable root is reported, never a blind write
                entry["warnings"].append(f"root unreadable: {type(error).__name__}: {error}")
                answer["programs"].append(entry)
                continue
            root_note = root_note or ""
            pause_rec = ProgRecords.pause(store, handle)
            if pause_rec is not None:
                entry["pause"], root_note = await _mirror_pause(store, wf, prog, handle, root_note, pause_rec,
                                                               dry_run, force_overwrite_mirror)
            cfg_rec = ProgRecords.program_config(store, handle)
            if cfg_rec is not None:
                try:
                    entry["policy"] = await _mirror_policy(store, wf, prog, handle, root_note, cfg_rec, dry_run,
                                                           force_overwrite_mirror)
                except MirrorDriftConflict:
                    raise
                except Exception as error:  # noqa: BLE001 — FM-3: a mirror failure is reported, never rolled back
                    entry["warnings"].append(f"policy mirror failed: {type(error).__name__}: {error}")
        answer["programs"].append(entry)
    return answer


def _sync_error(code: str, message: str, exit_code: int, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"schema": 1, "ok": False, "error": code, "message": message}, ensure_ascii=False))
    else:
        print(f"records_check --sync-mirrors: {message}", file=sys.stderr)
    return exit_code


def _sync_main(args) -> int:
    """--sync-mirrors: the guarded one-way mirror repair, with MirrorDriftConflict as exit 6 and zero writes."""
    import oc_common
    from engine.prog.store import EngineTypedNotMigrated
    from engine.store import Store

    async def go():
        with Store.open() as store:
            async with oc_common.Workflowy() as wf:
                return await sync_mirrors(store, wf, program=args.program, dry_run=args.dry_run,
                                          force_overwrite_mirror=args.force_overwrite_mirror)

    try:
        answer = asyncio.run(go())
    except MirrorDriftConflict as error:
        return _sync_error("mirror_drift", str(error), 6, args.json)
    except EngineTypedNotMigrated as error:
        return _sync_error("not_migrated", str(error), 3, args.json)
    except Exception as error:  # noqa: BLE001 — one loud failure line, never a traceback in place of the answer
        return _sync_error("failed", f"{type(error).__name__}: {' '.join(str(error).split())[:300]}", 1, args.json)
    if args.json:
        print(json.dumps(answer, ensure_ascii=False, indent=1))
    else:
        for entry in answer["programs"]:
            print(f"{entry['program']}: pause {entry['pause']} · policy {entry['policy']}")
            for warning in entry["warnings"]:
                print(f"  ⚠️ {warning}")
    return 0


# @beacon[
#   id=oc-records-check@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only root identity and YAML check (a missing program_interface is missing, not Records parse; a program_pause block is held to its own rules with its optional until admitted), plus the guarded one-way mirror repair --sync-mirrors [PROGRAM] [--dry-run] [--force-overwrite-mirror] which holds the program lock, refreshes pause/policy islands from prog_records and refuses uncaptured external drift as MirrorDriftConflict exit 6 with zero writes. Exit 0 parses with an identity block 1 missing or invalid records 2 unreadable 3 not migrated.,
# ]
def main(argv=None):
    """Check a root's required identity and its records without writing anything, or repair the one-way mirrors."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("program", nargs="?", help="the program root: [ap:CORE] or a UUID")
    parser.add_argument("--note", action="append", default=[], metavar="HANDLE", help="also check this note")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--sync-mirrors", action="store_true",
                        help="repair the one-way Workflowy mirror blocks from prog_records (refuses drift, exit 6)")
    parser.add_argument("--dry-run", action="store_true", help="with --sync-mirrors: show what would be written")
    parser.add_argument("--force-overwrite-mirror", action="store_true",
                        help="with --sync-mirrors: overwrite a divergent external block")
    args = parser.parse_args(argv)
    if args.sync_mirrors:
        return _sync_main(args)
    if args.program is None:
        parser.error("program is required unless --sync-mirrors is set")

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
