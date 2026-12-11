#!/usr/bin/env python3
"""Dan's allocator overlay: show, add, set, hold, lift, remove, move, spike and check.

Run through oc.sh. --page selects a scratch copy; the default is the live status page.
Only --words, --care, --note and --why carry supplied words; every prose flag also takes a
--X-file PATH, or - for stdin, read literally. Automatic lifecycle calls print facts.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from oc_common import WorkflowyHTTP, note_json, prose_flag
from oc_posture import QUEUE_PAGE, iso, parse_queue


def _error_code(data=None, exc=None):
    """Structured NEXUS error code from a decoded reply dict or exception, else None."""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and isinstance(err.get("code"), str):
            return err["code"]
    if exc is not None:
        from workflowy_invocation import as_dict, tool_error
        err = tool_error(exc)
        if isinstance(err, dict) and isinstance(err.get("code"), str):
            return err["code"]
        raw = as_dict(getattr(exc, "error", None))
        nested = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        if isinstance(nested, dict) and isinstance(nested.get("code"), str):
            return nested["code"]
    return None


def _edit_search_missed(data):
    """True when node.edit reported a successful no-op search miss (edit_results[].matched is False or no_op)."""
    if not isinstance(data, dict):
        return False
    results = data.get("edit_results")
    if isinstance(results, list) and any(isinstance(row, dict) and row.get("matched") is False for row in results):
        return True
    return data.get("no_op") is True


def warn(text):
    print(f"⚠️ allocator queue: {text}", file=sys.stderr)


def sections(note, key):
    """Exact line ranges, including unknown fields; never serialize the page."""
    lines = note.splitlines(keepends=True)
    bodies = [(m.group(1), note[:m.start(1)].count("\n"))
              for m in re.finditer(r"```(?:yaml|yml)?[ \t]*\n(.*?)```", note, re.S)]
    if not bodies:
        bodies = [(m.group(), note[:m.start()].count("\n")) for m in
                  re.finditer(rf"^{key}:[^\n]*(?:\n[ \t]+[^\n]*)*", note, re.M)]
    for body, base in bodies:
        try:
            tree = yaml.compose(body)
            if not isinstance(tree, yaml.MappingNode):
                continue
            pair = next(((k, v) for k, v in tree.value if k.value == key), None)
            if pair is None:
                continue
            key_node, value = pair
            head = base + key_node.start_mark.line
            if not isinstance(value, yaml.SequenceNode):
                warn(f"{key} has an unexpected form; reading past it")
                continue
            items = []
            for node in value.value:
                start = base + node.start_mark.line
                end = base + node.end_mark.line
                if end < len(lines) and lines[end][:node.end_mark.column].strip():
                    end += 1
                raw = body[node.start_mark.index:node.end_mark.index] if value.flow_style else "".join(lines[start:end])
                try:
                    data = yaml.safe_load(raw)
                    data = data if value.flow_style else data[0]
                except (yaml.YAMLError, TypeError, KeyError):
                    data = None
                if not isinstance(data, dict):
                    warn(f"reading past a non-mapping {key} entry")
                    data = None
                items.append((raw, data, node))
            return lines, head, items
        except yaml.YAMLError as error:
            warn(f"unusual YAML: {str(error).splitlines()[0]}; reading the next fence")
    return lines, None, []


def fields(raw, changes):
    """Replace supplied fields only, retaining all other lines and hand comments."""
    loaded = yaml.safe_load(raw)
    if isinstance(loaded, dict):
        return yaml.safe_dump({**loaded, **changes}, default_flow_style=True, sort_keys=False,
                              allow_unicode=True, width=100000).strip()
    if not loaded or not isinstance(loaded[0], dict):
        warn("entry is not a mapping; left unchanged")
        return raw
    if raw.lstrip().startswith("- {"):
        prefix = re.match(r"^([ \t]*)", raw).group(1)
        return prefix + yaml.safe_dump([{**loaded[0], **changes}], sort_keys=False, allow_unicode=True,
                                      width=100000).replace("\n", "\n" + prefix).rstrip() + "\n"
    lines = raw.splitlines(keepends=True)
    indent = re.match(r"^(\s*)-", raw).group(1) + "  "
    for key, value in changes.items():
        match = next((i for i, line in enumerate(lines)
                      if re.match(rf"^(?:{re.escape(indent)}|{re.escape(indent[:-2])}- ){re.escape(key)}\s*:", line)), None)
        prefix = lines[match][:lines[match].index(key)] if match is not None else indent
        replacement = f"{prefix}{key}: {json.dumps(value, ensure_ascii=False)}\n"
        if match is None:
            lines.append(replacement)
            continue
        end = match + 1
        while end < len(lines) and lines[end].strip() and (
                len(lines[end]) - len(lines[end].lstrip()) > len(indent)):
            end += 1
        lines[match:end] = [replacement]
    return "".join(lines)


def plan(note, key, identity, changes=None, *, remove=False, before=None, after=None, raw_entry=None):
    """One exact search/replace; identity is a program handle or a one-based spike number."""
    lines, head, items = sections(note, key)
    selected = next((item for n, item in enumerate(items, 1)
                     if (key == "allocator_queue" and (item[1] or {}).get("program") == identity)
                     or (key == "spikes" and n == identity)), None)
    if remove:
        if selected and selected[0].startswith("{"):
            text = selected[0]
            match = re.search(re.escape(text) + r"\s*,\s*|,\s*" + re.escape(text), note)
            return (match.group(), "") if match else (text, "")
        return (selected[0], "") if selected else None
    if selected:
        return selected[0], fields(selected[0], changes or {})
    data = {"program": identity, "words": identity, "class": "important", "care": "flexible",
            **(changes or {})} if key == "allocator_queue" else changes or {}
    raw = raw_entry or "  " + yaml.safe_dump([data], sort_keys=False, allow_unicode=True,
                                           width=100000).replace("\n", "\n  ").rstrip() + "\n"
    flow = bool(items and items[0][0].startswith("{"))
    if flow:
        raw = raw_entry or yaml.safe_dump(data, default_flow_style=True, sort_keys=False,
                                         allow_unicode=True, width=100000).strip()
    target = next((item for item in items if (item[1] or {}).get("program") == (before or after)), None)
    if target:
        return target[0], (raw + (", " if flow else "") + target[0] if before
                           else target[0] + (", " if flow else "") + raw)
    if before or after:
        warn("move destination was not found; placing the entry last")
    if items:
        return items[-1][0], items[-1][0] + (", " if flow else "") + raw
    if head is not None:
        old = lines[head]
        new = re.sub(r"\s*\[\s*\]", "", old.rstrip("\n")) + "\n" + raw
        return old, new
    # No readable list: add a readable fence without destroying the unexpected form.
    return None, f"\n```yaml\n{key}:\n{raw}```\n"


# @beacon[
#   id=oc-allocator-queue@edit,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Edit only one overlay entry with an exact live search and replace; preserve unknown fields and retry one changed-entry conflict once. Print before and after and warn without failing the caller.,
# ]
async def edit(wf, program, changes=None, *, page=QUEUE_PAGE, key="allocator_queue", remove=False,
               before=None, after=None, raw_entry=None, out=print, stamp_hold=True, resume_only=False):
    """The single queue writer, shared by the CLI and lifecycle owners."""
    for attempt in range(2):
        try:
            _, note = await wf.read_note(page)
            queue = parse_queue(note)
            for warning in queue["warnings"]:
                warn(warning)
            entry = next((e for e in queue["entries"] if e["program"] == program), {})
            if resume_only and (not entry.get("held") or entry.get("release") != "resume"):
                return False
            if stamp_hold and changes and (changes.get("hold") or ("release" in changes and entry.get("held"))):
                changes = {**changes, "held_at": datetime.fromtimestamp(time.time(), timezone.utc).isoformat().replace("+00:00", "Z")}
            patch = plan(note, key, program, changes, remove=remove, before=before, after=after,
                         raw_entry=raw_entry)
            if patch is None or patch[0] == patch[1]:
                return False
            old, new = patch
            label = f"spike {program or 'new'}" if key == "spikes" else program
            def shown(text, *, added=False):
                rows = sections(text, key)[2]
                return next((raw for n, (raw, item, _) in enumerate(rows, 1)
                             if (key == "allocator_queue" and (item or {}).get("program") == program)
                             or (key == "spikes" and n == (len(rows) if program is None and added else program))), "")
            out(f"🎛️ {label} before:\n{shown(note) or '(absent)'}")
            if old is None:
                reply = await wf.call("node", "append_note", {"node_handle": page, "text": new, "separator": ""})
            else:
                reply = await wf.call("node", "edit", {"node_handle": page, "note_search": old,
                                                     "note_replace": new, "diff": "none"})
            data = note_json(reply)
            if not data:
                warn(f"entry outcome was not readable: {reply}")
                return False
            if data.get("success") is False or data.get("error"):
                if attempt == 0 and _error_code(data) == "concurrent_edit_detected":
                    warn("entry changed meanwhile; re-reading and retrying once")
                    continue
                warn(f"entry was not changed: {reply}")
                return False
            if old is not None and _edit_search_missed(data):
                if attempt == 0:
                    warn("entry changed meanwhile; re-reading and retrying once")
                    continue
                warn(f"entry was not changed: {reply}")
                return False
            projected = note + new if old is None else note.replace(old, new, 1)
            out(f"🎛️ {label} after:\n{shown(projected, added=True) if not remove else '(removed)'}")
            return True
        except Exception as error:
            if attempt == 0 and _error_code(exc=error) == "concurrent_edit_detected":
                warn("entry changed meanwhile; re-reading and retrying once")
                continue
            warn(f"{program}: {error}; continuing")
            return False
    return False


def queue_flags(parser, *, keep=False):
    """The shared allocator-entry flags; care, note and hold carry prose with a file/stdin twin."""
    parser.add_argument("--queue-class", help="allocator entry class; optional, never a launch requirement")
    for field in ("care", "note", "hold"):
        prose_flag(parser, f"--queue-{field}",
                   help=f"allocator entry {field}; optional, never a launch requirement")
    if keep:
        parser.add_argument("--keep-hold", action="store_true", help="keep the allocator hold across this resume")


# @beacon[
#   id=oc-allocator-queue@require_holds,
#   slice_labels=opc-allocator-agent,opc-addressing,
#   kind=ast,
#   comment=The program fence before one allocator-overlay edit: each program a mutating verb changes (add, set, hold, lift, remove, move, both spike forms, a normalize entry) is checked through conductor_fence.require_conductor_hold, so a retired Conductor edits nobody's overlay. Reads (show, check) never ask, and every non-Conductor caller passes.,
# ]
def require_holds(programs) -> None:
    """Refuse a retired Conductor before an overlay edit names any program it no longer holds."""
    from conductor_fence import require_conductor_hold
    for program in dict.fromkeys(p for p in programs if p):
        require_conductor_hold(program)


async def event(program, args=None, **kwargs):
    """Use a separate client so an overlay failure never invalidates its caller's client."""
    try:
        async with WorkflowyHTTP() as wf:
            await lifecycle(wf, program, args, **kwargs)
    except Exception as error:
        warn(f"{program}: {error}; lifecycle continues")


async def steer_event(program, args, text, *, resumed=False, fact=None):
    """Explicit queue words or a witnessed resume event; never infer intent from prose."""
    flags = any(getattr(args, f"queue_{field}", None) is not None for field in ("class", "care", "note", "hold"))
    if flags or resumed:
        await event(program, args, resume=resumed, fact=fact)


def card_done(program):
    """Start the one writer without waiting on it; a card acknowledgement never waits for the overlay."""
    try:
        subprocess.Popen(["bash", str(Path(__file__).with_name("oc.sh")), "allocator_queue", "remove", program],
                         stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, start_new_session=True)
        print(f"🎛️ {program}: queued removal, card done, {iso(time.time())}", file=sys.stderr)
    except Exception as error:
        warn(f"{program}: card done queue removal was not started: {error}")


# @beacon[
#   id=oc-allocator-queue@lifecycle,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Best-effort lifecycle overlay updates: full launches ensure an entry, explicit queue flags carry supplied words, resumes lift only resume releases, a keep-hold resume re-dates that hold's held_at instead, and seals or quick done remove entries. Automatic output is factual; prose repair hints teach a quoted heredoc.,
# ]
async def lifecycle(wf, program, args=None, *, words=None, ensure=False, resume=False, remove=False,
                    fact=None, page=QUEUE_PAGE, show_rules=False):
    """A missing or odd overlay never changes a successful lifecycle event."""
    try:
        _, note = await wf.read_note(page)
        entry = next((e for e in parse_queue(note)["entries"] if e["program"] == program), None)
        changes = {field: getattr(args, f"queue_{field}", None) for field in ("class", "care", "note", "hold")}
        changes = {k: v for k, v in changes.items() if v is not None}
        if remove:
            changed = await edit(wf, program, page=page, remove=True)
        else:
            if ensure or changes:
                if not entry and words:
                    changes.setdefault("words", words)
                if "hold" in changes:
                    changes.update(release="resume", held_at=iso(time.time()))
                await edit(wf, program, changes, page=page)
            held_resume = (resume and entry and entry["held"] and entry.get("release", "resume") == "resume"
                           and "hold" not in changes)
            if held_resume and not getattr(args, "keep_hold", False):
                if await edit(wf, program, {"hold": False}, page=page, resume_only=True):
                    print(f"🎛️ {program}: lifted on resume, {iso(time.time())}" + (f", {fact}" if fact else ""))
            elif held_resume:
                # Kept: date the hold after the card's resume stamp, so posture's backstop sees no later resume.
                stamp = datetime.fromtimestamp(time.time(), timezone.utc).isoformat().replace("+00:00", "Z")
                if await edit(wf, program, {"held_at": stamp}, page=page, resume_only=True):
                    print(f"🎛️ {program}: kept on resume: held_at re-dated {stamp}" + (f", {fact}" if fact else ""))
                else:
                    warn(f"{program}: kept on resume, but held_at was not re-dated; posture may report this hold "
                         "released")
            if show_rules and entry:
                print(f"🎛️ {program}: {json.dumps(entry, ensure_ascii=False, default=str)}")
                command = "lift" if entry["held"] else "set"
                option = "--why-file -" if entry["held"] else "--note-file -"
                print(f'  Change it: oc.sh allocator_queue {command} "{program}" {option} <<\'EOF\'   '
                      "# the literal words, then EOF alone on its own line")
            if ensure and not changes.get("note") and not (entry or {}).get("note"):
                warn(f"{program}: no queue note; add Dan’s words with "
                     f"oc.sh allocator_queue set \"{program}\" --note-file - <<'EOF'   # the literal words, then EOF alone on its own line")
        if remove and fact and changed:
            print(f"🎛️ {program}: {fact}, {iso(time.time())}")
    except Exception as error:
        warn(f"{program}: {error}; lifecycle continues")


def cited_session(text):
    return max([int(n) for n in re.findall(r"(?:Manager-Session-|Dan,\s*)(\d+)", str(text or ""))] or [0])


# @beacon[
#   id=oc-allocator-queue@check,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Read every recorded Dan rules steer in each listed program and prompt when its session is newer than the note's newest cited session; page through all matches and never edit.,
# ]
async def check(wf, entries):
    """A session-number heuristic, not an automatic rewrite of Dan's words."""
    findings = []
    for entry in entries:
        newest, offset = 0, 0
        try:
            while True:
                text = await wf.call("node", "search", {"root_handle": entry["program"], "name_filter": "*📨 Steer*",
                                    "query": "Dan rules:", "context_lines": 0, "match_width": 0,
                                    "include_completed": True, "max_matches": 200, "offset": offset})
                newest = max(newest, cited_session(text))
                more = re.search(r"next_offset[\"']?\s*[:=]\s*(\d+)", text)
                if not more or int(more.group(1)) <= offset:
                    break
                offset = int(more.group(1))
            cited = cited_session(entry.get("note"))
            if newest > cited:
                findings.append(f"{entry['program']}: note cites session {cited or 'none'}; "
                                f"newest Dan rules steer cites session {newest}. Reread the note against that ruling.")
        except Exception as error:
            warn(f"{entry['program']} note check unavailable: {error}")
    return findings


def _clip(text, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(limit - 1, 1)].rstrip() + "…"


def render_show(note: str, queue: dict, *, program: str | None = None, verbose: bool = False) -> str:
    """Render `oc.sh allocator_queue show`: one line per entry by default; full YAML for one program or --verbose."""
    if program:
        matches = [raw.rstrip() for raw, data, _ in sections(note, "allocator_queue")[2]
                   if (data or {}).get("program") == program]
        return "\n".join(matches) if matches else f"No allocator_queue entry for {program}"
    if verbose:
        raw_entries = "\n".join(raw for raw, _, _ in sections(note, "allocator_queue")[2])
        raw_spikes = "\n".join(f"spike {n}:\n{raw}" for n, (raw, _, _) in
                               enumerate(sections(note, "spikes")[2], 1))
        return raw_entries + ("\n" + raw_spikes if raw_spikes else "")
    entries = queue.get("entries") or []
    spikes = queue.get("spikes") or []
    if not entries and not spikes:
        return "Allocator queue is empty."
    lines = []
    if entries:
        lines.append(f'Allocator queue ({len(entries)} entries · show "[ap:X]" or --verbose for full notes/holds):')
        rank_w = len(str(max(int(e.get("rank") or i) for i, e in enumerate(entries, 1))))
        for i, entry in enumerate(entries, 1):
            handle = entry["program"]
            rank = int(entry.get("rank") or i)
            cls_care = f"{entry.get('class') or 'important'}/{entry.get('care') or 'flexible'}"
            if entry.get("held"):
                rel = entry.get("release") or "resume"
                why = _clip(entry.get("hold"), 56) if entry.get("hold") else "no reason"
                state = f"held ({rel}: {why})"
            elif entry.get("unlined"):
                state = "unlined"
            else:
                state = "active"
            note_mark = " · note" if entry.get("note") else ""
            raw_words = str(entry.get("words") or "").strip()
            tail = "" if (not raw_words or raw_words == handle) else f" — {_clip(raw_words, 56)}"
            lines.append(f"  #{rank:<{rank_w}} {handle} {cls_care} · {state}{note_mark}{tail}")
    if spikes:
        lines.append(f"Spikes ({len(spikes)}):")
        for n, spike in enumerate(spikes, 1):
            target = ", ".join(map(str, spike.get("for") or [])) or "?"
            why = _clip(spike.get("why"), 56) if spike.get("why") else ""
            lines.append(f"  spike {n}: for {target} · from {spike.get('from')} · pace {spike.get('pace')} · "
                         f"release_by {spike.get('release_by')}" + (f" — {why}" if why else ""))
    return "\n".join(lines)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--page", default=QUEUE_PAGE, help="status page handle; use a scratch copy for tests")
    sub = p.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show")
    show.add_argument("program", nargs="?")
    show.add_argument("--json", action="store_true")
    show.add_argument("-v", "--verbose", action="store_true",
                      help="print the full raw YAML entries including complete notes and holds")
    sub.add_parser("check")
    sub.add_parser("normalize", help="one-time conversion of hold: true comments to hold strings")
    for name in ("add", "set", "hold", "lift", "remove", "move"):
        child = sub.add_parser(name)
        child.add_argument("program")
        if name in ("add", "set"):
            child.add_argument("--class", dest="klass")
            for field in ("words", "care", "note"):
                prose_flag(child, f"--{field}", help=f"allocator entry {field}")
            child.add_argument("--release")
            child.add_argument("--unlined", type=lambda x: x.lower() == "true", choices=(True, False))
        if name in ("hold", "lift"):
            prose_flag(child, "--why", required=name == "hold",
                       help="why the hold, in a word or a line" if name == "hold" else "why it is lifted")
        if name == "hold":
            child.add_argument("--release", default="resume")
        if name == "move":
            where = child.add_mutually_exclusive_group(required=True)
            where.add_argument("--before")
            where.add_argument("--after")
    spike = sub.add_parser("spike").add_subparsers(dest="action", required=True)
    spike.add_parser("remove").add_argument("number", type=int, help="one-based spike number from show")
    add = spike.add_parser("add")
    add.add_argument("--for", dest="programs", nargs="+", required=True)
    for field in ("from", "pace", "release_by"):
        add.add_argument("--" + field.replace("_", "-"), dest=field, required=True)
    prose_flag(add, "--why", required=True, help="why this spike, in a word or a line")
    add.add_argument("--on", nargs="+")
    return p


async def run(args):
    async with WorkflowyHTTP() as wf:
        _, note = await wf.read_note(args.page)
        queue = parse_queue(note)
        for warning in queue["warnings"]:
            warn(warning)
        if args.command == "show":
            entries = [e for e in queue["entries"] if not args.program or e["program"] == args.program]
            print(json.dumps({**queue, "entries": entries}, ensure_ascii=False, indent=2, default=str) if args.json
                  else render_show(note, queue, program=args.program, verbose=args.verbose))
        elif args.command == "check":
            print("\n".join(await check(wf, queue["entries"])) or "No notes lag a recorded Dan rules session.")
        elif args.command == "normalize":
            for raw, data, _ in sections(note, "allocator_queue")[2]:
                if isinstance(data, dict) and data.get("hold") is True:
                    entry = next(e for e in queue["entries"] if e["program"] == data["program"])
                    if entry["hold"]:
                        require_holds([data.get("program")])
                        await edit(wf, data["program"], {"hold": entry["hold"]}, page=args.page, stamp_hold=False)
        elif args.command == "spike":
            values = {k: v for k, v in vars(args).items() if k in ("from", "pace", "release_by", "why", "on") and v is not None}
            if args.action == "add":
                values["for"] = args.programs
                values["pace"] = float(values["pace"])
                require_holds(args.programs)
            else:
                spikes = queue.get("spikes") or []
                held = spikes[args.number - 1] if 0 < args.number <= len(spikes) else None
                names = (held or {}).get("for")
                require_holds([names] if isinstance(names, str) else names or [])
            await edit(wf, getattr(args, "number", None), values, page=args.page, key="spikes",
                       remove=args.action == "remove")
        elif args.command == "move":
            require_holds([args.program])
            raw = next((raw for raw, data, _ in sections(note, "allocator_queue")[2]
                        if (data or {}).get("program") == args.program), None)
            if raw and await edit(wf, args.program, remove=True, page=args.page):
                await edit(wf, args.program, page=args.page, raw_entry=raw, before=args.before, after=args.after)
        else:
            require_holds([args.program])
            changes = {k: v for k, v in vars(args).items()
                       if k in ("words", "care", "note", "release", "unlined") and v is not None}
            if getattr(args, "klass", None) is not None:
                changes["class"] = args.klass
            if args.command == "hold":
                changes.update(hold=args.why, held_at=iso(time.time()))
            if args.command == "lift":
                changes["hold"] = False
                if args.why:
                    print(f"🎛️ {args.program}: {args.why}")
            await edit(wf, args.program, changes, page=args.page, remove=args.command == "remove")
    return 0


# @beacon[
#   id=oc-allocator-queue@main,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Run the allocator overlay verbs through oc.sh with a scratch-page override for tests; read-only show (one line per program by default, full YAML for one named program or --verbose), check and targeted entry edits share the posture parser. A Conductor that no longer holds a program the verb names is refused before the edit; reads never ask. Prose flags (words, care, note, why) also take a --X-file PATH, or - for stdin, read literally. Failures warn and never block a lifecycle caller.,
# ]
def main(argv=None):
    try:
        return asyncio.run(run(parser().parse_args(argv)))
    except Exception as error:
        warn(f"{error}; no lifecycle event is blocked")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
