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


def known_repair(text, problem):
    """(fixed line, cause, how) for a known mistake, else (None, cause, how)."""
    if "unknown escape character" in problem:
        return (fix_escapes(text), "a backslash inside a double-quoted value (a Windows path, \\w, \\) …)",
                "write that backslash twice (\\\\), or put the value in single quotes")
    if "found '<scalar>'" in problem or "block end" in problem:
        return (fix_apostrophes(text), "an apostrophe inside a single-quoted value ends it early",
                "write the apostrophe twice ('') inside the value, or put the value in double quotes")
    if "mapping values are not allowed" in problem:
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
#   comment=Every YAML error in one fenced block of a note: parse, take the parser's error and line, apply the known repair for it in memory (an invalid escape in double quotes, an apostrophe in single quotes) and parse again, so the list holds every line one repair round must fix; an unknown problem ends the list. Each error carries its note line, cause, how to fix it and exact unique old → new text.,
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
            fixed, cause, how = known_repair(lines[mark.line], problem)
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


def check_note(note, keys=None, *, require_interface=False):
    """Check YAML and, for a program root only, report a missing identity through the shared root reader."""
    results = [{"block": key, "errors": block_errors(note, start, body)} for key, start, body in note_blocks(note, keys)]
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
#   comment=Read-only root identity and YAML check: a missing program_interface is missing not Records parse. Check the root and live ConductorState through the state pointer plus explicit notes; print each problem and available exact repair. Exit 0 parses with an identity block 1 missing or invalid records 2 unreadable.,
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
