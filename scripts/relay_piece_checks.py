#!/usr/bin/env python3
"""Relay-owned piece checks: scoped checker packet and explicit step-driven check phase.

Checker state and effects are the series' committed typed rows in the engine Store; a verdict is
only ever the checker's own ``relay piece-check submit`` row (``relay_piece_checks.verdict``),
never prose scraped from a note and never a polling wait. Every checker start, ring check,
single BACK steer, and release goes through ``oc.sh relay step`` and seat-addressed rings
(``program:[ap:P]``).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import time

import yaml


class ReturnRuleError(ValueError):
    """A refused return form: ``code`` names the refusal family and ``field`` the
    offending structured path; the message explains it in normal prose."""

    def __init__(self, message: str, *, code: str, field: str = ""):
        super().__init__(message)
        self.code, self.field = code, field


CHECK_MENU = ("accept", "repair: cheap", "repair: frontier", "contract")
RESOLVED_PHASES = ("applied", "escalated")
SELECTION_INSTRUCTION = (
    "The selection is complete. Read this packet, the named source diff and the cited "
    "governing clauses. Do not read the whole standing prompt, piece plan or leg Result. "
    "If a cited governing clause is needed, read that clause by window.")


def attribute_lines(mapping: dict) -> str:
    """Exact values as unfenced JSON attribute lines; never a YAML fence."""
    return "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}"
                     for key, value in mapping.items())


def _outside_fences(text: str) -> tuple[str, str | None]:
    """A text's lines outside every fence joined by newlines (fence lines dropped),
    and the kind of a fence still open at its end, or None."""
    kept, fenced = [], None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            if fenced is None:
                fenced = stripped[:3]
            elif stripped.startswith(fenced):
                fenced = None
            continue
        if fenced is None:
            kept.append(line)
    return "\n".join(kept), fenced


def _markdown_headings(text: str) -> list[tuple[int, int, str]]:
    """Static Markdown headings outside fenced blocks: ``(0-based line, level, title)``."""
    rows: list[tuple[int, int, str]] = []
    fenced: str | None = None
    for idx, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            if fenced is None:
                fenced = stripped[:3]
            elif stripped.startswith(fenced):
                fenced = None
            continue
        if fenced is not None:
            continue
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            rows.append((idx, len(match.group(1)), match.group(2).strip()))
    return rows


def _static_section(text: str, heading: str) -> str | None:
    """Extract one static Markdown section by exact case-insensitive heading match."""
    headings = _markdown_headings(text)
    target = heading.strip().casefold()
    lines = text.splitlines()
    for pos, (line_no, level, title) in enumerate(headings):
        if title.casefold() != target:
            continue
        end = len(lines)
        for other_line, other_level, _ in headings[pos + 1:]:
            if other_level <= level:
                end = other_line
                break
        body = "\n".join(lines[line_no + 1:end]).strip()
        return body or None
    return None


def _heading_matches(name: str, pid: str) -> bool:
    return name == pid or bool(re.fullmatch(rf"{re.escape(pid)}\s*[·:—–-].*", name))


def _piece_prose(prompt: str, pid: str, fence_start: int | None) -> str | None:
    """The piece's verbatim prose window from the static standing prompt at start time."""
    headings = _markdown_headings(prompt)
    rows = [row for row in headings if _heading_matches(row[2], pid)]
    if len(rows) != 1:
        return None
    line, level, _ = rows[0]
    lines = prompt.splitlines()
    end = len(lines)
    for other_line, other_level, _ in headings:
        if other_line > line and other_level <= level:
            end = min(end, other_line)
    if fence_start is not None and fence_start > line:
        end = min(end, fence_start)
    window = "\n".join(lines[line + 1:end]).strip("\n")
    return window or None


def _delegation_block(note: str) -> dict:
    """The standing DECISION's one piece_check_delegation block, validated as arming input."""
    import oc_relay as R
    found = []
    for fence in R.yaml_fences(note):
        try:
            value = yaml.safe_load(fence.body)
        except yaml.YAMLError:
            continue
        if isinstance(value, dict) and "piece_check_delegation" in value:
            found.append(value["piece_check_delegation"])
    R.require(len(found) == 1, "The standing DECISION must hold exactly one piece_check_delegation block")
    block = found[0]
    R.require(isinstance(block, dict), "piece_check_delegation must be a mapping")
    R.require(block.get("schema_version") == 1, "piece_check_delegation.schema_version must be 1")
    R.require(isinstance(block.get("series"), str) and bool(block["series"].strip()),
              "piece_check_delegation.series is required")
    pieces = block.get("pieces")
    R.require(isinstance(pieces, dict) and bool(pieces), "piece_check_delegation.pieces must be a non-empty mapping")
    for pid, selection in pieces.items():
        R.require(isinstance(selection, dict) and set(selection) == {"contract", "bindings"},
                  f"The delegation entry for {pid} has exactly contract and bindings")
        R.require(isinstance(selection["bindings"], list)
                  and all(isinstance(b, str) and bool(b.strip()) for b in selection["bindings"]),
                  f"{pid}.bindings must be a list of standing line ids")
        R.require(isinstance(selection["contract"], list) and bool(selection["contract"]),
                  f"{pid}.contract must be a non-empty list of windows")
        for window in selection["contract"]:
            R.require(isinstance(window, dict) and set(window) == {"handle", "revision", "start_line", "end_line"},
                      f"{pid}: a contract window has handle, revision, start_line and end_line")
            R.require(isinstance(window["handle"], str) and bool(window["handle"].strip()),
                      f"{pid}: a contract window handle is required")
            R.require(isinstance(window["revision"], (int, str)) and str(window["revision"]).strip(),
                      f"{pid}: a contract window revision is required")
            for field in ("start_line", "end_line"):
                R.require(R.integer(window[field]) and window[field] >= 1,
                          f"{pid}: a contract window's {field} must be a positive line number")
            R.require(window["start_line"] <= window["end_line"], f"{pid}: a contract window is empty")
    return block


def _purpose(runtime, program: str) -> dict:
    """Read the program's purpose/SkyView handle and static excerpt explicitly (no silent swallow)."""
    handle = program
    _, note = runtime.read(program)
    match = re.search(r"(?im)^(?:\s*\*{0,2})?(?:purpose|skyview)\s*[:\-]\s*(\[ap:[A-Z0-9]+\])", note)
    if match:
        handle = match[1]
        _, note = runtime.read(handle)
    section = _static_section(note, "Purpose") or _static_section(note, "SkyView")
    chosen = section if section else "\n".join(note.splitlines()[:8])
    text = _outside_fences(chosen)[0]
    return {"handle": handle, "text": (text or "").strip()[:2000]}


def validate_piece_check_arming(args, runtime, plan: dict, prompt: str) -> dict | None:
    """Validate the two arming fields together and resolve the standing DECISION's
    explicit per-piece selections into sources the packet can use. None when unset."""
    import oc_relay as R
    ruling = getattr(args, "piece_check_ruling", None)
    agents = getattr(args, "piece_check_agent", None)
    if not ruling and not agents:
        return None
    R.require(bool(ruling) and bool(agents) and bool(str(agents).strip()),
              "Give both --piece-check-ruling and --piece-check-agent, or neither")
    core = R.series_core(ruling)
    try:
        _, note = runtime.read(ruling)
    except Exception as exc:
        raise R.FormError(f"The piece-check ruling could not be read: {exc}") from None
    block = _delegation_block(note)
    series = f"[ap:{R.series_core(args.series)}]"
    R.require(block["series"] == series, "The delegation block names a different series")
    planned = {p["id"]: p for p in plan["pieces"]}
    lines = R.standing_lines(prompt)
    fence = R.yaml_form(prompt, "pieces")[1]
    for pid in block["pieces"]:
        R.require(pid in planned, f"The delegation names unknown piece {pid}")
    sources = {}
    for pid, selection in block["pieces"].items():
        window = _piece_prose(prompt, pid, fence.start)
        R.require(window is not None,
                  f"The standing prompt holds no unambiguous prose window for piece {pid}")
        bindings = []
        for sid in selection["bindings"]:
            R.require(sid in lines, f"The delegation names unknown standing line {sid} for {pid}")
        for sid in lines:
            if sid in set(selection["bindings"]):
                bindings.append({"id": sid, "text": lines[sid]["text"]})
        contract = []
        for spec in selection["contract"]:
            try:
                _, text = runtime.read(spec["handle"])
            except Exception as exc:
                raise R.FormError(f"The contract window {spec['handle']} for {pid} could not be read: {exc}") from None
            window_lines = text.splitlines()
            R.require(spec["end_line"] <= len(window_lines),
                      f"The contract window {spec['handle']} lines {spec['start_line']}–{spec['end_line']} "
                      f"exceed the note's {len(window_lines)} lines")
            body = "\n".join(window_lines[spec["start_line"] - 1:spec["end_line"]])
            contract.append({"handle": spec["handle"], "revision": spec["revision"],
                             "start_line": spec["start_line"], "end_line": spec["end_line"],
                             "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(), "text": body})
        sources[pid] = {"paragraph": window, "block": copy.deepcopy(planned[pid]),
                        "bindings": bindings, "contract": contract}
    try:
        purpose = _purpose(runtime, args.program)
    except Exception as exc:
        raise R.FormError(f"The program purpose for {args.program} could not be read: {exc}") from None
    return {"ruling": f"[ap:{core}]", "purpose": purpose,
            "delegation": block, "sources": sources}


def _check_id(series: str, piece: str, number: int) -> str:
    """The one delegated check's stable id, shared by its packet and its first row."""
    import oc_relay as R
    return f"PC-{R.series_core(series)}-{piece}-{number}"


def _prerequisites(plan: dict, pid: str) -> list[str]:
    by_id = {p["id"]: p for p in plan["pieces"]}
    seen, stack = [], list(by_id[pid]["after"])
    while stack:
        dep = stack.pop()
        if dep in seen:
            continue
        seen.append(dep)
        stack.extend(by_id[dep]["after"])
    return [p["id"] for p in plan["pieces"] if p["id"] in set(seen)]


def _leg_by_number(state: dict, number: int) -> dict | None:
    return next((leg for leg in state["legs"] if leg["leg"] == number), None)


def _check_lines(leg: dict) -> list[str]:
    checks = (leg.get("evaluation") or {}).get("checks") or leg.get("checks") or []
    rows = []
    for check in checks:
        row = f"{check['id']} · {check['status']}"
        if check.get("reason"):
            row += f" · {check['reason']}"
        if check.get("detail"):
            row += f" · {' '.join(str(check['detail']).splitlines())}"
        rows.append(row)
    return rows


def _red_or_unknown(leg: dict) -> list[str]:
    facts = leg.get("facts") or {}
    rows = []
    for row in facts.get("tests") or []:
        code = row.get("exit_code")
        if code == "unknown" or (isinstance(code, int) and code != 0):
            rows.append(f"{row.get('id')}: {row.get('run')} (exit {code})")
    rows += [str(line) for line in (facts.get("last_errors") or [])[:5]]
    return rows


# @beacon[
#   id=oc-relay@piece_check_packet,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Builds the scoped checker packet with its committed check id and absolute stable launcher command, retaining complete file locators and explicit unavailable evidence without a live verdict parser.,
# ]
def piece_check_packet(state: dict, leg: dict, piece: str, number: int) -> dict:
    """The selected material itself, never an instruction to reload whole pages."""
    arming = state.get("piece_check") or {}
    sources = (arming.get("sources") or {}).get(piece)
    if not sources:
        raise ReturnRuleError(
            f"The delegation index names no selection for held piece {piece}; "
            f"the fixed packet cannot be made without the Conductor's explicit selection",
            code="missing_reference", field=f"piece_check_delegation.pieces[{piece}]")
    plan = state["plan"]
    entry = next((p for p in plan["pieces"] if p["id"] == piece), None)
    if entry is None:
        raise ReturnRuleError(f"Held piece {piece} is not in the series plan",
                              code="missing_reference", field=f"pieces[{piece}]")
    records = state.get("piece_checks") or []
    prior = next((r for r in reversed(records) if r["piece"] == piece and r["number"] == number - 1), None)
    if number > 1 and prior is None:
        raise ReturnRuleError(f"Check {number} for {piece} has no recorded first check",
                              code="missing_reference", field=f"piece_checks[{piece}:{number}]")
    phase = state.get("piece_check_phase") or {}
    selection = leg.get("check_selection") or {}
    git = leg.get("git") or {}
    addendum = leg.get("addendum") or {}
    if selection.get("status") == "unknown" and (selection.get("evidence") or {}).get("file"):
        check_lines = ["Evidence unknown · " + selection["detail"] + " · evidence "
                       + json.dumps(selection["evidence"], ensure_ascii=False, sort_keys=True)]
        red_or_unknown = list(check_lines)
        base, head = git.get("base"), git.get("head")
    elif "checks" in selection:
        check_lines = []
        for check in selection["checks"]:
            line = f"{check['id']} · {check['status']}"
            if check.get("reason"):
                line += f" · {check['reason']}"
            locator = check.get("evidence") or {}
            if locator.get("file"):
                line += " · evidence " + json.dumps(locator, ensure_ascii=False, sort_keys=True)
            elif locator.get("handle"):
                line += f" · evidence {locator['handle']} {locator.get('section')}[{locator.get('key')}]"
            check_lines.append(line)
        red_or_unknown = []
        for issue in selection.get("issues") or []:
            line = f"{issue.get('id')} ({issue.get('piece')}) · {issue.get('result')}"
            if issue.get("run") is not None:
                line += f" · {issue['run']}"
            elif (issue.get("evidence") or {}).get("file"):
                line += " · command and expectation by evidence locator"
            else:
                line += f" · {issue.get('run')}"
            if issue.get("exit") is not None:
                line += f" · exit {issue['exit']}"
            if (issue.get("evidence") or {}).get("file") and "stdout_chars" in issue:
                line += f" · {issue.get('stdout_chars')} output chars"
            elif issue.get("stdout_chars"):
                line += f" · {issue.get('stdout_chars')} output chars, closing: {issue.get('stdout_tail')}"
            locator = issue.get("evidence") or {}
            if locator.get("file"):
                line += " · evidence " + json.dumps(locator, ensure_ascii=False, sort_keys=True)
            elif locator.get("handle"):
                line += f" · evidence {locator['handle']} {locator.get('section')}[{locator.get('key')}]"
            red_or_unknown.append(line)
        base, head = selection.get("base"), selection.get("head")
    else:
        check_lines = _check_lines(leg)
        red_or_unknown = _red_or_unknown(leg)
        base, head = git.get("base"), git.get("head")
    worktree = state["options"]["worktree"]
    if number > 1:
        reason = f"a second check, of the repair of what piece check {prior.get('socket')} found"
    else:
        reason = (phase.get("reasons") or {}).get(piece, "planned")
    first = None
    if prior is not None:
        findings = "\n".join(line for line in (prior.get("findings") or "").splitlines()
                             if not line.lstrip().startswith("PIECE CHECK · "))
        first = {"handle": prior.get("socket"), "line": prior.get("line"),
                 "verdict": (prior.get("verdict") or {}).get("verdict"), "findings": findings}
    purpose = dict(arming.get("purpose") or {})
    purpose["text"] = _outside_fences(purpose.get("text") or "")[0].strip()
    packet = {
        "piece": piece, "number": number,
        "kind": "repair" if piece in (state.get("reopened") or {}) else "build",
        "purpose": purpose, "ruling": arming.get("ruling"),
        "paragraph": sources["paragraph"], "block": sources["block"],
        "prerequisites": _prerequisites(plan, piece),
        "bindings": sources["bindings"], "contract": sources["contract"],
        "leg": {"leg": leg.get("leg"), "socket": leg.get("socket"), "addendum": addendum,
                "departures": addendum.get("departures") or [], "check_lines": check_lines,
                "red_or_unknown": red_or_unknown, "base": base, "head": head},
        "range": {"from": base, "to": head, "worktree": worktree},
        "tests": {"piece": entry.get("tests") or [], "acceptance": plan["series"]["acceptance_files"],
                  "runner": plan["series"]["tests"]["run"]},
        "check": {"number": number, "id": _check_id(state["series"], piece, number),
                  "reason": reason, "first": first},
        "pins": {"from": base, "to": head,
                 "prompt_sha256": state["standing_prompt"]["sha256"]},
    }
    packet["note"] = _packet_note(state, packet)
    return packet


def _packet_note(state: dict, packet: dict) -> str:
    import oc_relay as R
    piece, number = packet["piece"], packet["number"]
    frm, to = packet["range"]["from"], packet["range"]["to"]
    leg, first = packet["leg"], packet["check"]["first"]
    note = "session_role: PIECE_CHECKER\n\n"
    note += ("You are a quick worker checking one finished piece of a relay series before later pieces "
             "build on it. Change nothing in the product: no commit to the series' branch, no Workflowy "
             "edit except this note.\n\n")
    note += ("**Build no limitation, refusal or safety \"for Dan's own good\". When you believe a safety "
             "is needed, put it in your note under `## Proposals`, not in a finding.** Dan is one person "
             "on his own machines. The absence of a limitation the contract and the purpose do not ask "
             "for is not a finding.\n\n")
    note += SELECTION_INSTRUCTION + "\n\n"
    note += "## Why this piece is checked\n\n"
    note += (f"Piece {piece} · check {number} · {packet['check']['id']} · "
             f"why: {packet['check']['reason']}\n"
             f"Standing delegation DECISION: {packet['ruling']} (the standing DECISION that delegates this "
             f"plain check; every other outcome goes to the Conductor)\n"
             f"Program purpose {packet['purpose'].get('handle')}: {packet['purpose'].get('text', '')}\n"
             f"{piece} was {'repaired' if packet['kind'] == 'repair' else 'built'} by leg {leg['leg']} "
             f"(evaluation from its landing), range {frm}..{to} in {packet['range']['worktree']}; the "
             f"leg's socket is {leg['socket']}. The source diff: git -C {packet['range']['worktree']} "
             f"diff {frm}..{to}\n\n")
    note += "## The piece\n\n"
    excerpt = packet["paragraph"].strip()
    kind = _outside_fences(excerpt)[1]
    note += excerpt + (f"\n{kind}" if kind else "") + "\n\n"
    note += "Complete piece block (exact field values):\n\n"
    note += attribute_lines(packet["block"]) + "\n\n"
    note += "## Its prerequisites\n\n"
    note += (", ".join(packet["prerequisites"]) if packet["prerequisites"] else "None") + "\n\n"
    note += "## Binding and standing lines (in source order)\n\n"
    note += ("\n".join(f"{b['id']} · {b['text'].strip()}" for b in packet["bindings"])
             if packet["bindings"] else "None") + "\n\n"
    note += "## Selected contract windows\n\n"
    for window in packet["contract"]:
        excerpt = window["text"].strip()
        kind = _outside_fences(excerpt)[1]
        note += (f"{window['handle']} rev {window['revision']} · lines {window['start_line']}–"
                 f"{window['end_line']} · sha256 {window['sha256']}\n{excerpt}"
                 + (f"\n{kind}" if kind else "") + "\n\n")
    note += "## The building leg's report (addendum and departures only)\n\n"
    note += f"Leg {leg['leg']} addendum (exact values):\n\n"
    note += attribute_lines(leg["addendum"]) + "\n\n"
    note += "Departures:\n\n"
    note += ("\n".join(f"- {line}" for line in leg["departures"]) if leg["departures"] else "None") + "\n\n"
    note += "That evaluation's check lines:\n\n"
    note += ("\n".join(f"- {line}" for line in leg["check_lines"]) if leg["check_lines"] else "None") + "\n\n"
    note += "Red or unknown items:\n\n"
    note += ("\n".join(f"- {line}" for line in leg["red_or_unknown"]) if leg["red_or_unknown"] else "None") + "\n\n"
    note += f"Base/head: {leg['base']}..{leg['head']}\n\n"
    note += "## Its tests\n\n"
    tests = packet["tests"]
    note += (f"Piece tests: {', '.join(tests['piece']) if tests['piece'] else 'None'}\n"
             f"Acceptance files: {', '.join(tests['acceptance']) if tests['acceptance'] else 'None'}\n"
             f"Series tests run: {tests['runner']}\n\n")
    if first is not None:
        note += "## The first check\n\n"
        excerpt = first["findings"].strip()
        kind = _outside_fences(excerpt)[1]
        note += (f"The first check {first['handle']} ended {first['verdict']}: its line was "
                 f"{first['line']}. Its findings and reproductions:\n\n{excerpt}"
                 + (f"\n{kind}" if kind else "") + "\n\n")
    note += "## Your procedure\n\n"
    note += ("1. Read this packet's material, the diff between the two commits, and the leg's addendum "
             "and departures above.\n")
    note += (f"2. Run the piece's tests and its acceptance tests at {to}. On a second check, first re-run "
             f"at {to} each reproduction the first check recorded, and say whether it still reproduces. "
             f"Write the smallest tests that would fail if the piece were wrong at its real boundary "
             f"(a real file, process or parser) and at the seams later pieces will use. In a worktree of "
             f"your own made from {to} (never {packet['range']['worktree']}: the relay owns its branch), "
             f"commit them only to the scratch branch `check/{R.series_core(state['series'])}-{piece}-{number}` and "
             f"run them; remove that worktree when you are done (the branch stays as evidence).\n")
    note += ("3. Land with `## Result`, then write `## Check` in this note: each finding with its reproduction "
             "(the test, the command, observed, expected), or \"no finding\"; then what you did not reach.\n")
    note += (f"4. Commit the typed verdict with the relay launcher. That committed row is the only verdict the "
             f"relay reads; a line of prose in this note is never parsed.\n\n"
             f"   {_submission_command(state, packet['check']['id'])}\n\n"
             f"   The menu: {' | '.join(CHECK_MENU)}. `--note-file` is optional; "
             f"its text is kept as the verdict's reason and findings. accept: nothing reproduced that later "
             f"pieces would build on wrongly. repair: cheap: a reproduced defect a cheap implementer can "
             f"fix from your finding alone. repair: frontier: a seam, a guard or data path, a design "
             f"judgment, or anything you are unsure of. contract: the plan itself is unclear or "
             f"contradicts the code. When unsure between cheap and frontier, write frontier.\n\n")
    note += "Write no YAML blocks. Then reply `done` and this note's handle.\n"
    return note


def piece_check_rows(state: dict) -> dict:
    """The series report's and pre-screen's piece-check projection: applications,
    repairs, check attempts, and unresolved causes, each row factual."""
    records = state.get("piece_checks") or []
    ruling = (state.get("piece_check") or {}).get("ruling")
    series = state["series"]
    applications = [{"series": series, "piece": r["piece"], "check": r["id"], "number": r["number"],
                     "leg": r["leg"], "evaluation": r["evaluation"],
                     "verdict": (r.get("verdict") or {}).get("verdict"),
                     "reason": (r.get("verdict") or {}).get("reason"), "action": r.get("action"),
                     "ruling": ruling, "socket": r.get("application"), "check_socket": r.get("socket")}
                    for r in records if r.get("application")]
    repairs = [{"series": series, "piece": r["piece"], "check": r.get("socket"), "ruling": ruling}
               for r in records if r.get("action") == "reopen" and not r.get("not_applied")]
    attempts = [{"series": series, "piece": r["piece"], "check": r["id"], "agent": a.get("agent"),
                 "session": a.get("session"), "status": a.get("status"),
                 "start": a.get("start"), "end": a.get("end")}
                for r in records for a in r.get("attempts", [])]
    unresolved = [{"series": series, "piece": r["piece"], "check": r["id"], "phase": r.get("phase"),
                   "verdict": (r.get("verdict") or {}).get("verdict"), "line": r.get("line"),
                   "detail": r.get("problem")}
                  for r in records if r.get("phase") != "applied"]
    phase = state.get("piece_check_phase") or {}
    for piece in phase.get("queue") or []:
        unresolved.append({"series": series, "piece": piece, "check": None, "phase": "queued",
                           "verdict": None, "line": None,
                           "detail": (phase.get("reasons") or {}).get(piece)})
    return {"applications": applications, "repairs": repairs, "attempts": attempts,
            "unresolved": unresolved}


def _record(state: dict, check_id: str) -> dict:
    return next(c for c in state["piece_checks"] if c["id"] == check_id)


def _deactivate(run, note: str = "") -> None:
    run.writer.update_piece_check_phase(run.series, active=False, note=note)


def _escalate(state, reason: str, detail: str, *, landing_stop="held") -> dict:
    return {"state": "escalate", "reason": reason, "detail": detail,
            "checks": state.get("piece_checks", []), "landing_stop": landing_stop}


def _pending(run, reason: str = "") -> dict:
    return {"state": "pending", "checks": run.read().get("piece_checks", []), "reason": reason}


def _waiting(run, reason: str = "", **extra) -> dict:
    return {"state": "waiting", "checks": run.read().get("piece_checks", []), "reason": reason, **extra}


def _stop(run, runtime, reason: str, problem: str = "", *, landing_stop="held", note: str = "") -> dict:
    """Journal the phase stop first so re-entered steps reach the same stop cleanly."""
    phase = run.read().get("piece_check_phase") or {}
    if not phase.get("stop"):
        run.writer.update_piece_check_phase(
            run.series, stop_reason=reason, stop_detail=problem or "",
            stop_landing_stop=landing_stop, stop_note=note or reason)
    return _finish_phase(run, runtime, run.read())


def _landing_records(state) -> list:
    phase = state.get("piece_check_phase") or {}
    records = state.get("piece_checks") or []
    pieces = {c["piece"] for c in records
              if c["leg"] == phase.get("leg") and c["evaluation"] == phase.get("evaluation")}
    return [c for c in records if c["piece"] in pieces]


def _unapplied_reopens(state) -> list:
    phase = state.get("piece_check_phase") or {}
    reopened = state.get("reopened") or {}
    return [c for c in state.get("piece_checks") or []
            if c["leg"] == phase.get("leg") and c["evaluation"] == phase.get("evaluation")
            and c.get("action") == "reopen" and c.get("phase") == "applied" and c["number"] == 1
            and (reopened.get(c["piece"]) or {}).get("check") != c.get("socket")]


def _check_line(state, record) -> str:
    ruling = (state.get("piece_check") or {}).get("ruling")
    where = f" ({record['socket']})" if record.get("socket") else ""
    text = (f"{record['piece']} check {record['number']}{where}: "
            f"{record.get('line') or record.get('problem') or 'no check line'}")
    if record.get("not_applied"):
        return text + f" · not applied: {record['not_applied']}"
    if record.get("action") == "reopen":
        held = ((state.get("reopened") or {}).get(record["piece"]) or {}).get("check") == record.get("socket")
        return text + (f" · re-opened under {ruling}" if held else "")
    if record.get("action") == "release":
        return text + f" · released under {ruling}"
    return text


def _stop_detail(state, stop: dict, extra: str = "") -> str:
    phase = state.get("piece_check_phase") or {}
    lines = [phase.get("cause_detail", ""), *(_check_line(state, c) for c in _landing_records(state)),
             *(f"{piece} · not checked" for piece in phase.get("queue") or [])]
    problem = stop.get("problem") or ""
    if problem and problem not in "\n".join(lines):
        lines.append(problem)
    return "\n".join(x for x in (*lines, extra) if x)


def _stop_outcome(state, stop: dict, extra: str = "") -> dict:
    return _escalate(state, stop["reason"], _stop_detail(state, stop, extra),
                     landing_stop=stop["landing_stop"])


def _not_applied(run, runtime, records: list, why: str) -> None:
    """Record a cheap reopen that no transition applied so the Conductor rules on it."""
    for record in records:
        if record.get("application"):
            section = (f"## Not applied\n\n{record['piece']} was not re-opened: {why}. It stays in "
                       f"done; the Conductor rules on it at the series stop.")
            _, note = runtime.read(record["application"])
            if section not in note:
                runtime.append(record["application"], section)
        run.writer.update_piece_check(
            run.series, record["id"], not_applied_reason=why, phase="escalated",
            problem=f"The reopen was not applied: {why}")


def _stage_name(check_id: str) -> str:
    return f"piece_check:{check_id}"


# @beacon[
#   id=oc-relay@advance_piece_checks,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Explicit step-driven delegated piece-check advancement: starts checker stages via U2-P5 seat-addressed rings, completes missing BACK rings by key, releases strictly on passed ring plus committed relay_piece_checks.verdict (never polling or reading sockets), sends at most one keyed BACK steer, and finishes phase transitions under series CAS.,
# ]
def advance_piece_checks(run, runtime) -> dict:
    """Advance delegated piece checks by one explicit Conductor ``relay step`` act (zero polling)."""
    state = run.read()
    phase = state.get("piece_check_phase") or {}
    if not phase.get("active"):
        return {"state": "continued", "checks": state.get("piece_checks", []),
                "reason": "The check phase is not active"}
    if phase.get("stop"):
        return _finish_phase(run, runtime, state)
    current = _record(state, phase["current"]) if phase.get("current") else None
    if state.get("cancel_requested") and (current is None or current.get("phase") in RESOLVED_PHASES):
        return _stop(run, runtime, "cancelled",
                     "The running check's result was collected; no repair or dependant was started",
                     landing_stop=None, note="cancelled")
    if current is None:
        queue = phase.get("queue") or []
        if not queue:
            return _finish_phase(run, runtime, state)
        return _open_check(run, state, phase, queue[0])
    if current["phase"] == "prepared":
        return _capture_check(run, runtime, state, current)
    if current["phase"] == "captured":
        return _start_check(run, runtime, state, current)
    if current["phase"] in ("running", "followup", "resolved"):
        return _step_running_check(run, runtime, state, current)
    if current["phase"] == "landed":
        return _land_check(run, runtime, state, current)
    if current["phase"] == "applied":
        return _complete_resolution(run, runtime, state, current)
    if current["phase"] in ("escalated", "failed"):
        return _stop(run, runtime, "check_due", current.get("problem") or "", note="escalated")
    return _pending(run, "The check is already applied")


def _complete_resolution(run, runtime, state, current) -> dict:
    phase = state.get("piece_check_phase") or {}
    resolved = list(phase.get("resolved") or [])
    if current["id"] not in resolved:
        resolved.append(current["id"])
        run.writer.update_piece_check_phase(run.series, current_check_id=None, resolved=resolved)
    elif phase.get("current") == current["id"]:
        run.writer.update_piece_check_phase(run.series, current_check_id=None)
    return _pending(run, "The applied check is settled")


def _open_check(run, state, phase, piece) -> dict:
    import oc_relay as R
    records = state.get("piece_checks") or []
    orphan = next((c for c in reversed(records)
                   if c["piece"] == piece and c["phase"] == "prepared" and not c.get("socket")
                   and c["leg"] == phase["leg"] and c.get("evaluation") == phase.get("evaluation")
                   and (c.get("pins") or {}).get("prompt_sha256") == state["standing_prompt"]["sha256"]
                   and c.get("application") is None), None)
    if orphan is not None:
        check_id = orphan["id"]
    else:
        number = 1 + sum(1 for c in records if c["piece"] == piece)
        check_id = _check_id(state["series"], piece, number)
        if not any(c["id"] == check_id for c in records):
            leg = _leg_by_number(state, phase["leg"]) or {}
            git = leg.get("git") or {}
            try:
                run.writer.open_piece_check(
                    run.series, check_id=check_id, piece_id=piece, leg_num=phase["leg"],
                    phase="prepared", check_num=number, evaluation_num=phase.get("evaluation"),
                    kind="repair" if piece in (state.get("reopened") or {}) else "build",
                    reason=(phase.get("reasons") or {}).get(piece, "planned"),
                    pins={"from": git.get("base"), "to": git.get("head"),
                          "prompt_sha256": state["standing_prompt"]["sha256"]})
            except R.RelayConflict:
                pass
    queue = [p for p in phase.get("queue") or [] if p != piece]
    run.writer.update_piece_check_phase(run.series, current_check_id=check_id, queue=queue)
    return _pending(run, f"Check {check_id} opened")


def _capture_check(run, runtime, state, current) -> dict:
    """Capture the checker packet once directly by stored socket handle (zero title scans)."""
    import oc_relay as R
    leg = _leg_by_number(state, current["leg"]) or {}
    eval_row = next(
        (ev for ev in leg.get("evaluations") or [] if ev.get("number") == current.get("evaluation")),
        None,
    )
    if eval_row is not None and (eval_row.get("evidence") or {}).get("file"):
        selection = R.evaluation_check_selection(runtime, state, leg, current["evaluation"])
        leg = {**leg, "check_selection": selection}
    try:
        packet = piece_check_packet(state, leg, current["piece"], current["number"])
    except ReturnRuleError as exc:
        return _stop(run, runtime, "check_due", str(exc), note="packet")
    title = f"🔎 Piece check · {state['unit']} · S{state['n']} · {current['piece']} · {current['number']}"
    socket = current.get("socket")
    if socket is None:
        socket = runtime.capture(state["series"], title, packet["note"])
        _, readback = runtime.read(socket)
        R.require(readback.strip() == packet["note"].strip(),
                  "The piece-check socket could not be read back after capture")
    run.writer.update_piece_check(run.series, current["id"], socket_ap=socket, phase="captured")
    return _pending(run, f"Check {current['id']} captured")


def _start_check(run, runtime, state, current) -> dict:
    """Start one piece-check stage via U2-P5 seat-addressed ring + CAS attach (zero polling)."""
    import oc_relay as R
    attempt = int(current.get("attempt_num") or 1)
    if current.get("session") and current.get("m1_message_id"):
        run.writer.update_piece_check(run.series, current["id"], phase="running")
        return _waiting(run, "The checker session is already attached",
                        check_id=current["id"], session=current["session"],
                        m1_message_id=current["m1_message_id"])
    agents = (state.get("cast") or {}).get("piece_check") or []
    agent = agents[min(current.get("agent_index", 0), len(agents) - 1)] if agents else None
    stage = _stage_name(current["id"])
    body = (
        f"You are the delegated piece checker for {state['series']} check {current['id']} "
        f"(piece {current['piece']}). Read your socket {current['socket']} in full, run the checks, "
        f"and commit your typed verdict with:\n{_submission_command(state, current['id'])}"
    )
    started = runtime.start_stage(
        run=run,
        series=state["series"],
        program=state["program"],
        stage_kind="piece_check",
        stage_key=current["id"],
        stage_name=stage,
        attempt_num=attempt,
        role="relay-auditor",
        socket=current["socket"],
        body=body,
        agent=agent,
    )
    if started.get("conflict"):
        return _waiting(run, f"Checker {current['id']} already owned by M1 target {started['session']}",
                        check_id=current["id"], session=started["session"],
                        m1_message_id=started["m1_message_id"])
    attempts = [
        *current.get("attempts", []),
        {"agent": started.get("agent") or agent, "session": started["session"],
         "start": R.utc_now(), "status": "running"},
    ]
    run.writer.update_piece_check(run.series, current["id"], attempts=attempts)
    return _waiting(run, f"Checker started as {started['session']}",
                    check_id=current["id"], session=started["session"],
                    m1_message_id=started["m1_message_id"])


def _step_running_check(run, runtime, state, current) -> dict:
    """Evaluate a running/followup/resolved checker strictly by ring state + typed verdict row."""
    attempt = int(current.get("attempt_num") or 1)
    stage = _stage_name(current["id"])
    seat = f"program:{state['program']}"
    back_mid = current.get("back_message_id")
    m1_mid = current.get("m1_message_id")

    # Retry rule (15-s15:74): if BACK was recorded without its ring, arm that ring first.
    if back_mid is not None:
        ring_completed = runtime.ensure_stage_back_ring(
            series=state["series"],
            program=state["program"],
            stage_name=stage,
            attempt_num=attempt,
            back_message_id=int(back_mid),
        )
        if ring_completed:
            return _waiting(run, f"Completed missing BACK ring for {current['id']}",
                            check_id=current["id"], back_message_id=int(back_mid))
        target_mid = int(back_mid)
    else:
        if m1_mid is None:
            return _start_check(run, runtime, state, current)
        target_mid = int(m1_mid)

    # Ring must have passed (Room.rings / message state) before release or BACK — never early release.
    if not runtime.stage_ring_passed(target_mid, seat=seat):
        return _waiting(run, f"Checker ring on M-{target_mid} has not passed yet",
                        check_id=current["id"], session=current.get("session"),
                        waiting_on_message_id=target_mid)

    record = _record(run.read(), current["id"])
    verdict = _committed_verdict(record)
    if verdict is not None:
        landed = record.get("landed") or {}
        if landed.get("session") != record.get("session"):
            run.writer.update_piece_check(
                run.series, record["id"],
                landed_session_id=record.get("session"), landed_at=time.time(), phase="landed",
            )
        return _land_check(run, runtime, run.read(), _record(run.read(), record["id"]))

    # Ring passed with no committed verdict: either send one keyed BACK or fail.
    if back_mid is not None:
        problem = "The checker submitted no committed piece-check verdict after BACK"
        run.writer.mark_stage_failed(
            run.series, stage_kind="piece_check", stage_key=record["id"],
            attempt_num=attempt, detail=problem,
        )
        return _stop(run, runtime, "check_due", problem, note="verdict not submitted")

    sid = record.get("session")
    if not sid or not runtime.session_eligible_for_back(sid):
        problem = f"The checker session {sid or 'none'} ended or closed without a committed piece-check verdict"
        run.writer.mark_stage_failed(
            run.series, stage_kind="piece_check", stage_key=record["id"],
            attempt_num=attempt, detail=problem,
        )
        return _stop(run, runtime, "check_due", problem, note="checker gone")

    back_body = (
        f"BACK from the relay\nNo committed piece-check verdict is recorded for {record['id']}.\n"
        f"Commit the typed verdict with:\n{_submission_command(state, record['id'])}\n"
        f"The menu: {' | '.join(CHECK_MENU)}. The committed row is the verdict; no line of this note is parsed."
    )
    sent_mid = runtime.send_stage_back(
        run=run,
        series=state["series"],
        program=state["program"],
        stage_kind="piece_check",
        stage_key=record["id"],
        stage_name=stage,
        attempt_num=attempt,
        session_id=sid,
        socket=record.get("socket"),
        body=back_body,
        reason="verdict not submitted",
    )
    return _waiting(run, "Sent one keyed BACK steer for committed piece-check verdict",
                    check_id=record["id"], session=sid, back_message_id=sent_mid)


def _committed_verdict(record) -> dict | None:
    """The checker's committed verdict row (``relay_piece_checks.verdict``), never a note line."""
    value = record.get("verdict")
    if isinstance(value, dict):
        verdict, reason = value.get("verdict"), value.get("reason")
        line = value.get("line") or record.get("line")
    else:
        verdict, reason = value, record.get("verdict_reason")
        line = record.get("line")
    if not verdict:
        return None
    verdict, reason = str(verdict), (reason or "")
    line = line or (f"PIECE CHECK · {record['piece']} · {verdict}"
                    + (f" · {reason}" if reason else ""))
    return {"verdict": verdict, "reason": reason, "line": line}


def _submission_command(state, check_id: str) -> str:
    import oc_relay as R
    return (f"bash {R.stable_entry('scripts/oc.sh', origin=__file__)} relay piece-check submit "
            f'--series "{state["series"]}" --check-id {check_id} '
            "--verdict 'accept' --note-file /absolute/findings.txt --json")


# @beacon[
#   id=oc-relay@_land_check,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Resolves a ring-passed piece check strictly from its committed relay_piece_checks.verdict row with zero socket reads, landing-marker heuristics, or follow-up loops.,
# ]
def _land_check(run, runtime, state, current) -> dict:
    """Apply a committed piece-check verdict directly; missing verdict escalates without reading sockets."""
    record = _record(run.read(), current["id"])
    verdict = _committed_verdict(record)
    if verdict is None:
        problem = "The checker landed with no committed relay_piece_checks.verdict row"
        run.writer.update_piece_check(run.series, record["id"], problem=problem, phase="escalated")
        return _stop(run, runtime, "check_due", problem, note="verdict missing")
    findings = record.get("findings") or ""
    run.writer.update_piece_check(run.series, record["id"], verdict_line=verdict["line"],
                                  findings_text=findings)
    return _resolve_verdict(run, runtime, _record(run.read(), record["id"]), verdict)


def _settle_phase(run, check_id: str) -> None:
    phase = run.read().get("piece_check_phase") or {}
    resolved = list(phase.get("resolved") or [])
    if check_id not in resolved:
        resolved.append(check_id)
    run.writer.update_piece_check_phase(run.series, current_check_id=None, resolved=resolved)


def _resolve_verdict(run, runtime, current, verdict) -> dict:
    if not verdict:
        return _stop(run, runtime, "check_due",
                     "A resolved check carries no committed verdict row", note="missing verdict")
    if verdict.get("line") and not current.get("line"):
        run.writer.update_piece_check(run.series, current["id"], verdict_line=verdict["line"])
        current = _record(run.read(), current["id"])
    state = run.read()
    ruling = (state.get("piece_check") or {}).get("ruling")
    piece = current["piece"]
    if verdict["verdict"] == "accept":
        application = _capture_application(run, runtime, state, current, "release",
                                           f"{piece} accepted; only its C14a hold is released under {ruling}")
        run.writer.update_piece_check(run.series, current["id"], application_ap=application,
                                      action="release", phase="applied")
        _settle_phase(run, current["id"])
        return _pending(run, f"{piece} accepted under {ruling}")
    if verdict["verdict"] == "repair: cheap" and current["number"] == 1:
        application = _capture_application(run, runtime, state, current, "reopen",
                                           f"{piece} re-opened for repair under {ruling}; its check "
                                           f"{current['socket']} is kept in Re-opened")
        run.writer.update_piece_check(run.series, current["id"], application_ap=application,
                                      action="reopen", phase="applied")
        _settle_phase(run, current["id"])
        return _pending(run, f"{piece} re-opened for repair under {ruling}")
    run.writer.update_piece_check(run.series, current["id"], problem=verdict["verdict"], phase="escalated")
    return _stop(run, runtime, "check_due", note=verdict["verdict"])


def _capture_application(run, runtime, state, current, action, outcome) -> str:
    """Capture the piece-check application once by stored handle (zero title scans)."""
    import oc_relay as R
    if current.get("application"):
        return current["application"]
    title = f"Piece check application · {state['series']} · {current['piece']} · {current['number']}"
    block = {"piece_check_application": {
        "series": state["series"], "piece": current["piece"], "check": current["id"],
        "check_socket": current.get("socket"), "leg": current["leg"], "evaluation": current["evaluation"],
        "kind": current["kind"], "from": (current.get("pins") or {}).get("from"),
        "to": (current.get("pins") or {}).get("to"),
        "ruling": (state.get("piece_check") or {}).get("ruling"),
        "verdict": (current.get("verdict") or {}).get("verdict"),
        "reason": (current.get("verdict") or {}).get("reason"), "line": current.get("line"),
        "action": action, "outcome": outcome}}
    note = "```yaml\n" + yaml.safe_dump(block, sort_keys=False, allow_unicode=True) + "```\n"
    handle = runtime.capture(state["series"], title, note)
    _, readback = runtime.read(handle)
    R.require(readback.strip() == note.strip(), "The application capture could not be read back")
    return handle


# @beacon[
#   id=oc-relay@_finish_phase,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Ends or stops the check phase through typed resume admission under series CAS without legacy owner_pid witnesses or returns.jsonl projection.,
# ]
def _finish_phase(run, runtime, state) -> dict:
    """End or stop the piece-check phase through typed resume admission under series CAS."""
    import oc_relay as R
    state = run.read()
    checks = state.get("piece_checks") or []
    phase = state.get("piece_check_phase") or {}
    stop = phase.get("stop")
    if phase.get("transitioned"):
        _deactivate(run, (stop or {}).get("note") or "transitioned")
        if stop:
            return _stop_outcome(run.read(), stop)
        return {"state": "continued", "checks": checks, "reason": "The delegated checks completed"}
    if stop:
        reopens = _unapplied_reopens(state)
        if reopens and stop["landing_stop"] != "held":
            _not_applied(run, runtime, reopens,
                         f"the series stopped ({stop['reason']}) before the reopen transition")
            reopens = []
        if not reopens:
            _deactivate(run, stop["note"])
            return _stop_outcome(run.read(), stop)
        detail = _stop_detail(state, stop)
    else:
        resolved = phase.get("resolved") or []
        applied = [c for c in checks if c["id"] in resolved and c.get("phase") == "applied"]
        if not applied:
            _deactivate(run, "nothing applied")
            return {"state": "continued", "checks": checks, "reason": "No delegated check was applied"}
        reopens = [c for c in applied if c.get("action") == "reopen" and c["number"] == 1]
        detail = "\n".join(x for x in [
            phase.get("cause_detail", ""),
            *[f"{c['piece']} check {c['number']}: {c.get('line')}" for c in applied]] if x)
    orders = []
    for record in reopens:
        orders.append(("--reopen", record["piece"]))
        orders.append(("--check", record["socket"]))
    args = argparse.Namespace(orders=orders, ruling=state["piece_check"]["ruling"],
                              acceptance_changed=[], audit_deferred=False)
    admission_state = state
    if (state.get("outcome") or {}).get("landing_stop") != "held":
        admission_state = {**state, "outcome": {"code": 3, "reason": "check_due",
                                                 "detail": detail, "landing_stop": "held"}}
    try:
        admitted = R.prepare_resume_inputs(admission_state, args, runtime)
    except R.FormError as exc:
        if reopens:
            _not_applied(run, runtime, reopens, f"the mechanical reopen was refused: {exc}")
        _deactivate(run, "transition refused")
        return _stop_outcome(run.read(), stop or {"reason": "check_due", "landing_stop": "held"},
                             f"The mechanical reopen was refused: {exc}")
    phase_outcome = None
    if stop:
        phase_outcome = {"code": 3, "reason": stop["reason"],
                         "detail": _stop_outcome(state, stop)["detail"],
                         "landing_stop": stop["landing_stop"], "note": stop["note"]}
    try:
        R.commit_resume(run, args, admitted, expected_version=state["revision"],
                        finish_piece_check_phase=True, phase_outcome=phase_outcome)
    except R.RelayConflict:
        return {"state": "pending", "checks": run.read().get("piece_checks", []),
                "reason": "The state moved during the check transition"}
    if stop:
        return _stop_outcome(run.read(), stop)
    return {"state": "continued", "checks": run.read().get("piece_checks", []),
            "reason": "The delegated checks completed and the transition is durable"}
