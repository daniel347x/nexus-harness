#!/usr/bin/env python3
"""Do caller-named Workflowy notes' fenced YAML blocks parse? Pure read-only YAML syntax check.

    oc.sh records_check HANDLE [--note HANDLE ...] [--json]

Reads only the note handles named by the caller (via ``node.read``; any read failure exits 2 naming the handle;
zero child discovery, zero swallows, zero store access). Reports only ``parses``, ``does not parse`` (with PyYAML's
parser message, note line, and exact targeted repair snippet), or ``block absent``. Claims nothing about meaning.
A YAML parser stops at its first error, so the check applies each known syntax repair in memory (never written) and
parses again to list every line the same repair round must fix; an unknown problem ends the list ("fix it and run
this again"). Exit 0 every checked block parses or is absent · 1 one or more blocks do not parse · 2 a named note
could not be read or arguments were rejected.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
import json
import re
import sys

FENCE = re.compile(r"```(?:yaml|yml)?[ \t]*\n(.*?)```", re.S)
DOUBLE_QUOTE_ESCAPES = set('0abtnvfre "/\\N_LPxuU\t')
MAX_ERRORS = 25


class NoteReadError(RuntimeError):
    """A caller-named Workflowy note could not be read; carries the handle and original error."""

    def __init__(self, handle: str, cause: Exception) -> None:
        self.handle = handle
        self.cause = cause
        super().__init__(f"could not read {handle}: {type(cause).__name__}: {cause}")


def fix_escapes(text: str) -> str:
    """Double each backslash that starts an escape YAML refuses inside a double-quoted value (\\w → \\\\w)."""
    out, i, inside = [], 0, False
    while i < len(text):
        ch = text[i]
        if ch == '"':
            inside = not inside
        elif ch == "\\" and inside:
            following = text[i + 1:i + 2]
            if following and following in DOUBLE_QUOTE_ESCAPES:
                out.append(text[i:i + 2])
                i += 2
                continue
            out.append("\\\\")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def fix_apostrophes(text: str) -> str | None:
    """Double each apostrophe inside a one-line single-quoted value (it's → it''s); None when the line is not one."""
    stripped = text.rstrip()
    match = re.match(r"^(\s*(?:-\s+)?(?:[^\s'\"#][^:]*?:\s+)?)'(.*)'$", stripped)
    if not match:
        return None
    body = match.group(2).replace("''", "'")
    return match.group(1) + "'" + body.replace("'", "''") + "'" + text[len(stripped):]


def known_repair(text: str, error, mark=None):
    """(fixed line, cause, how) from PyYAML's typed exception class, problem_mark and line syntax, never problem text."""
    import yaml

    if mark is None and isinstance(error, yaml.YAMLError):
        mark = getattr(error, "problem_mark", None)
    if isinstance(error, yaml.scanner.ScannerError):
        fixed_esc = fix_escapes(text)
        if fixed_esc != text:
            return (
                fixed_esc,
                "a backslash inside a double-quoted value (a Windows path, \\w, \\) …)",
                "write that backslash twice (\\\\), or put the value in single quotes",
            )
    if isinstance(error, (yaml.parser.ParserError, yaml.scanner.ScannerError)):
        fixed_apo = fix_apostrophes(text)
        if fixed_apo is not None and fixed_apo != text:
            return (
                fixed_apo,
                "an apostrophe inside a single-quoted value ends it early",
                "write the apostrophe twice ('') inside the value, or put the value in double quotes",
            )
    if (
        isinstance(error, yaml.scanner.ScannerError)
        and mark is not None
        and mark.column < len(text)
        and text[mark.column] == ":"
    ):
        return None, "a ': ' inside an unquoted value", "put that value in quotes"
    return None, "malformed YAML", "correct that line so the block parses"


def snippet(note: str, old_line: str, new_line: str) -> tuple[str, str]:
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
#   comment=Pure YAML syntax errors in one fenced block of a note: parse with PyYAML, classify from PyYAML's typed exception class and problem_mark plus the source line (never problem prose), apply each known syntax repair in memory and parse again so the list holds every line one repair round must fix; an unknown problem ends the list. Each error carries its note line, PyYAML's problem message, cause, how to fix it and exact unique old → new text.,
# ]
def block_errors(note: str, block_start: int, body: str) -> list[dict]:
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
                errors.append({
                    "line": None,
                    "problem": problem,
                    "cause": "malformed YAML",
                    "fix": "correct the block so it parses",
                    "old": None,
                    "new": None,
                    "text": "",
                })
                return errors
            fixed, cause, how = known_repair(lines[mark.line], error, mark)
            entry = {
                "line": offset + mark.line + 1,
                "problem": problem,
                "cause": cause,
                "fix": how,
                "old": None,
                "new": None,
                "text": lines[mark.line].strip()[:80],
            }
            if fixed is not None and fixed != lines[mark.line]:
                entry["old"], entry["new"] = snippet(note, lines[mark.line], fixed)
            errors.append(entry)
            if entry["old"] is None or any(e["line"] == entry["line"] for e in errors[:-1]):
                return errors  # unknown, or a repair that did not take: fix it and run the check again
            lines[mark.line] = fixed
    return errors


def note_blocks(note: str, keys: Sequence[str] | None = None) -> list[tuple[str, int, str]]:
    """[(block key, start offset, body)] for every fenced YAML block of a note (keys: only blocks holding one)."""
    out = []
    for match in FENCE.finditer(note or ""):
        body = match.group(1)
        found = re.findall(r"^([A-Za-z_][\w]*)\s*:", body, re.M)
        if keys and not any(k in found for k in keys):
            continue
        out.append((", ".join(dict.fromkeys(found)) or "yaml", match.start(1), body))
    return out


def check_note(text: str, *, keys: Sequence[str] | None = None) -> list[dict]:
    """Pure YAML syntax check on a note's fenced blocks.

    Returns ``[]`` when no matching fenced YAML block is present (block absent), or one dict per matching block:
    ``{"block": key, "status": "parses" | "does not parse", "errors": [...]}``. Claims nothing about meaning.
    """
    raw = text or ""
    results = []
    for key, start, body in note_blocks(raw, keys):
        errors = block_errors(raw, start, body)
        results.append({
            "block": key,
            "status": "parses" if not errors else "does not parse",
            "errors": errors,
        })
    return results


def summary(results: Sequence[dict]) -> str:
    """One-line summary naming the first PyYAML problem and every affected note line, or '' when all parse."""
    errors = [e for r in results for e in r["errors"]]
    if not errors:
        return ""
    first = errors[0]
    where = f" at note line {first['line']}" if first["line"] is not None else ""
    text = f"{first['problem']}{where}" + (f" ({first['text'][:60]}…)" if first["text"] else "")
    more = [str(e["line"]) for e in errors[1:]]
    return text + (f"; {len(errors)} errors in all, at note lines {first['line']}, {', '.join(more)}" if more else "")


async def read_named_notes(wf, handles: Sequence[str]) -> list[tuple[str, str, str]]:
    """Read only the caller-named note handles via ``wf.read_note`` in caller order; never discovers or swallows."""
    notes: list[tuple[str, str, str]] = []
    for handle in handles:
        try:
            name, note = await wf.read_note(handle)
        except Exception as error:  # noqa: BLE001 — fail loud by handle name; never swallow
            raise NoteReadError(handle, error) from error
        notes.append((handle, name, note))
    return notes


def _clean_name(name: str | None) -> str:
    return re.sub(r"^\[name: not editable\]\s*", "", name or "").strip()


def _note_status(results: Sequence[dict]) -> str:
    if any(r["errors"] for r in results):
        return "does not parse"
    if results:
        return "parses"
    return "block absent"


def render(checked: Sequence[tuple[str, str, list[dict]]]) -> tuple[str, int]:
    """Format pure syntax-check results for each caller-named note → (text, error_count)."""
    lines: list[str] = []
    total = 0
    block_count = 0
    for handle, name, results in checked:
        clean = _clean_name(name)
        lines.append(f"records_check {handle} · {clean[:90]}" if clean else f"records_check {handle}")
        if not results:
            lines.append(f"· {handle}: block absent")
            continue
        for result in results:
            errors = result["errors"]
            block_count += 1
            total += len(errors)
            if not errors:
                lines.append(f"✓ {handle} ({result['block']}): parses")
                continue
            lines.append(f"✗ {handle} ({result['block']}): does not parse ({len(errors)} error(s))")
            for e in errors:
                lines.append(f"  note line {e['line']}: {e['problem']}: {e['cause']}")
                lines.append(
                    f"    repair: replace «{e['old']}» with «{e['new']}»"
                    if e["old"] is not None
                    else f"    repair: {e['fix']} (then run this check again: it shows any later error)"
                )
    if total:
        lines.append(
            f"{total} parse error(s). Correct the named notes (use each exact repair as a targeted node.edit, "
            "changing nothing else), then run this check again until every block parses."
        )
    elif block_count:
        lines.append("All checked blocks parse.")
    else:
        lines.append("No fenced YAML blocks found (block absent).")
    return "\n".join(lines), total


# @beacon[
#   id=oc-records-check@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Pure read-only YAML syntax check CLI over caller-named note handles (HANDLE and repeatable --note HANDLE; optional --json): reads only named handles via node.read (exit 2 naming the handle on any read failure; zero child discovery, swallows or store access) and reports only parses, does not parse (with PyYAML's parser message and exact repairs), or block absent; exit 0 when all checked blocks parse or are absent, 1 on parse errors, 2 on read or argument failure.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    """Check YAML syntax of fenced blocks in caller-named Workflowy notes without discovering or writing anything."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("handle", metavar="HANDLE", help="note handle to check: [ap:CORE] or a UUID")
    parser.add_argument(
        "--note",
        action="append",
        default=[],
        metavar="HANDLE",
        help="also check this note handle (repeatable)",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    args = parser.parse_args(argv)
    handles = list(dict.fromkeys([args.handle, *args.note]))

    async def run():
        from oc_view import Workflowy

        async with Workflowy() as wf:
            return await read_named_notes(wf, handles)

    try:
        notes = asyncio.run(run())
    except NoteReadError as error:
        msg = " ".join(str(error.cause).split())[:300]
        print(f"records_check: could not read {error.handle}: {type(error.cause).__name__}: {msg}", file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 — fail loud by handle name; never swallow
        msg = " ".join(str(error).split())[:300]
        print(f"records_check: could not read {handles[0]}: {type(error).__name__}: {msg}", file=sys.stderr)
        return 2

    checked = [(handle, name, check_note(note)) for handle, name, note in notes]
    error_count = sum(len(b["errors"]) for _, _, results in checked for b in results)
    block_count = sum(len(results) for _, _, results in checked)
    if args.json:
        overall_status = (
            "does not parse" if error_count > 0
            else "parses" if block_count > 0
            else "block absent"
        )
        payload = {
            "handles": handles,
            "notes": [
                {
                    "handle": handle,
                    "name": _clean_name(name),
                    "status": _note_status(results),
                    "blocks": results,
                }
                for handle, name, results in checked
            ],
            "status": overall_status,
            "error_count": error_count,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        text, _ = render(checked)
        print(text)
    return 1 if error_count > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
