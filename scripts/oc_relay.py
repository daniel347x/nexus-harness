#!/usr/bin/env python3
"""the series relay; not the proxy's relay marker (`oc_relay_marker`).

The standing prompt's sha256 is the hex digest of its note's UTF-8 bytes,
exactly as the Workflowy API returns them: no newline or whitespace normalization.
YAML fences are extracted as text, then parsed only with yaml.safe_load.

RelayStore is the sole owner of the typed relay tables in engine.sqlite3.
Readers use Room snapshots; there is no mutable JSON state file or lock journal.
Each evaluation's complete measured body is staged as immutable evidence on
disk before its typed progress and hash are committed for append-only recovery.
Legacy record format 1 appends one full
fenced YAML block whose first key is facts to the leg. Stored compact format 2
(a state without the field is legacy, and resume never upgrades it) keeps every
byte of evidence once: the complete payload is captured as a canonical
evidence item inside the series' one 🧾 Evidence Anchor Dock — discovered by its
relay_evidence identity, never a title match — and the leg receives only a
compact facts summary carrying the evidence handle, one-line check rows with
locators, and every red or unknown done-when item. C8's run list and C10's
integrity entries are canonical at facts.claims and facts.git.value.integrity;
published checks refer to them instead of serializing them again. Evidence is
published before the summary that points at it, and both the Dock and each
item are adopted by key and exact staged body after a lost acknowledgement.
Facts are gathered at F, including the eligible done-when metadata for formats
2 and 3. Format 3 stages canonical JSON files in series scratch, keeps only a
small Workflowy entry point, and projects counts and exact file locators
without raw output tails. Stored formats never change on resume.
"""
from __future__ import annotations

import hashlib
import ast
import fnmatch
import argparse
import asyncio
import contextlib
import copy
import io
import json
import os
import re
import subprocess
import sys
import time
import threading
import sqlite3
import shlex
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml
import relay_file_records as file_records

from oc_common import prose_flag
from oc_landing import read_landing
from published_source import stable_entry
from engine.relay.store import RelayConflict, RelayError, RelayNotFound, RelayNotMigrated, RelayStore
from engine.room import Room
from engine.store import Store
from engine.relay.schema import normalize_role


# @beacon[
#   id=oc-relay@retained_ledger_rows,
#   slice_labels=opc-basic,opc-relay-series,
#   kind=ast,
#   comment=Exports Runtime.ledger's retained calls and tools plus its programs' daily history. Past the detail horizon the export names daily totals instead of inventing retired calls or tool inputs.,
# ]
def retained_ledger_rows(db, ids):
    """The retained export used by Runtime.ledger; historical detail is explicitly coarse."""
    marks = ",".join("?" for _ in ids)
    result = {
        "calls": [dict(r) for r in db.execute(
            f"SELECT * FROM calls WHERE session_id IN ({marks}) ORDER BY timestamp,id", ids)],
        "tools": [dict(r) for r in db.execute(
            f"SELECT * FROM tool_calls WHERE session_id IN ({marks}) ORDER BY started_at,id", ids)],
    }
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily' AND type='table'").fetchone():
        daily = [dict(r) for r in db.execute(
            f"SELECT * FROM daily WHERE program_root IN (SELECT program_root FROM sessions WHERE id IN ({marks})) "
            "ORDER BY day,provider,model,billing_account", ids)]
        if daily:
            result.update(daily=daily, history_note="past 30 days: daily totals")
    return result


class FormError(ValueError):
    """A malformed locked relay form, with a checkable explanation."""


@dataclass(frozen=True)
class Fence:
    text: str
    body: str
    start: int
    end: int


def yaml_fences(note: str) -> list[Fence]:
    """Extract complete YAML fences without interpreting their contents."""
    lines = note.splitlines(keepends=True)
    result = []
    opening = None
    marker = ""
    for index, line in enumerate(lines):
        stripped = line.strip()
        if opening is None:
            if stripped in ("```yaml", "```yml", "~~~yaml", "~~~yml"):
                opening, marker = index, stripped[:3]
        elif stripped == marker:
            result.append(Fence("".join(lines[opening:index + 1]),
                                "".join(lines[opening + 1:index]), opening, index))
            opening = None
    return result


def yaml_form(note: str, key: str) -> tuple[dict, Fence]:
    """Find a locked top-level form, never a carried nested example."""
    found = []
    errors = []
    for fence in yaml_fences(note):
        try:
            value = yaml.safe_load(fence.body)
        except yaml.YAMLError as exc:
            errors.append(str(exc))
            continue
        if isinstance(value, dict) and key in value:
            found.append((value, fence))
    if not found:
        raise FormError(f"Missing or invalid {key} YAML block" + (f": {errors[0]}" if errors else ""))
    if len(found) > 1:
        raise FormError(f"More than one {key} YAML block")
    return found[0]


def require(condition: bool, detail: str) -> None:
    if not condition:
        raise FormError(detail)


def keys(value, required, label: str) -> None:
    require(isinstance(value, dict), f"{label} must be a mapping")
    missing = set(required) - value.keys()
    require(not missing, f"{label} is missing keys: {', '.join(sorted(missing))}")


def strings(value, label: str) -> None:
    require(isinstance(value, list) and all(isinstance(x, str) for x in value),
            f"{label} must be a list of strings")


def integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def prompt_sha256(note: str) -> str:
    return hashlib.sha256(note.encode("utf-8")).hexdigest()


# @beacon[
#   id=oc-relay@parse_piece_block,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Parses the piece plan with safe YAML and validates the optional check field, expectations and dependency graph.,
# ]
def parse_piece_block(note: str) -> dict:
    """Read the piece block, defaulting check to null and validating the after graph."""
    block, _ = yaml_form(note, "pieces")
    keys(block, ("pieces", "series"), "Piece block")
    pieces, series = block["pieces"], block["series"]
    require(isinstance(pieces, list) and bool(pieces), "pieces must be a non-empty list")
    ids = []
    item_ids = set()
    for piece in pieces:
        keys(piece, ("id", "risk", "route", "after", "touches", "tests", "size", "done_when"), "Piece")
        pid = piece["id"]
        require(isinstance(pid, str) and bool(pid.strip()), "Piece id must be a non-empty string")
        require(pid not in ids, f"Duplicate piece id: {pid}")
        ids.append(pid)
        require(piece["risk"] in ("low", "high"), f"{pid}: risk must be low or high")
        require(piece["route"] is None if piece["risk"] == "low"
                else piece["route"] in ("decide", "tests-first", "frontier"),
                f"{pid}: invalid route for its risk")
        require(piece.setdefault("check", None) in (None, "after"), f"{pid}.check must be null or after")
        for field in ("after", "touches", "tests"):
            strings(piece[field], f"{pid}.{field}")
        keys(piece["size"], ("calls", "land_by"), f"{pid}.size")
        for field in ("calls", "land_by"):
            require(integer(piece["size"][field]) and piece["size"][field] >= 0,
                    f"{pid}.size.{field} must be a non-negative integer")
        require(isinstance(piece["done_when"], list) and bool(piece["done_when"]),
                f"{pid}.done_when must be a non-empty list")
        for item in piece["done_when"]:
            keys(item, ("id", "kind"), f"{pid}.done_when item")
            iid = item["id"]
            require(isinstance(iid, str) and bool(iid.strip()) and iid not in item_ids,
                    f"{pid}: invalid or duplicate done-when id")
            item_ids.add(iid)
            require(item["kind"] in ("test", "check", "review"), f"{iid}: invalid kind")
            if item["kind"] == "review":
                require(isinstance(item.get("text"), str) and bool(item["text"].strip()),
                        f"{iid}: review needs text")
            else:
                require(isinstance(item.get("run"), str) and bool(item["run"].strip()),
                        f"{iid}: test or check needs run")
                expect = item.get("expect")
                require(isinstance(expect, dict) and bool(expect), f"{iid}: expect must be a non-empty mapping")
                require(set(expect) <= {"exit", "stdout_contains", "stdout_equals"}, f"{iid}: invalid expect key")
                if "exit" in expect:
                    require(integer(expect["exit"]), f"{iid}: expect.exit must be an integer")
                for field in ("stdout_contains", "stdout_equals"):
                    if field in expect:
                        require(isinstance(expect[field], str), f"{iid}: expect.{field} must be a string")
    by_id = {p["id"]: p for p in pieces}
    visiting, visited = set(), set()

    def visit(pid):
        require(pid in by_id, f"Unknown after piece: {pid}")
        require(pid not in visiting, f"after cycle at {pid}")
        if pid in visited:
            return
        visiting.add(pid)
        for dep in by_id[pid]["after"]:
            visit(dep)
        visiting.remove(pid)
        visited.add(pid)

    for pid in ids:
        visit(pid)
    keys(series, ("allowed_paths", "acceptance_files", "tests", "push"), "series")
    for field in ("allowed_paths", "acceptance_files"):
        strings(series[field], f"series.{field}")
    keys(series["tests"], ("paths", "run"), "series.tests")
    strings(series["tests"]["paths"], "series.tests.paths")
    require(isinstance(series["tests"]["run"], str) and bool(series["tests"]["run"].strip()),
            "series.tests.run must be a non-empty string")
    require(series["push"] in ("required", "none"), "series.push must be required or none")
    return block


# @beacon[
#   id=oc-relay@standing_lines,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Scan unfenced standing-prompt prose for S1..Sn line IDs and [binding] markers without re-parsing YAML fences.,
# ]
def standing_lines(note: str) -> dict[str, dict]:
    """Read prose line ids; YAML itself is never searched with this expression."""
    result = {}
    fenced = False
    for line in note.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        match = re.match(r"^\s*(?:[-*]\s+)?\[?(S\d+)\]?(?::|\s|[.·])\s*(.*)$", line)
        if match:
            require(match[1] not in result, f"Duplicate standing line id: {match[1]}")
            result[match[1]] = {"text": line, "binding": "[binding]" in match[2]}
    return result


ROLES = {
    "step-down implementer": "STEP_DOWN_IMPLEMENTER",
    "step-up implementer": "STEP_UP_IMPLEMENTER",
    "implementer": "IMPLEMENTER",
}
HEADER_KEYS = ("program", "unit", "series", "leg", "role", "pieces", "standing_prompt", "clause", "step_up", "ruling")
ADDENDUM_KEYS = ("landing", "pieces_done", "piece_open", "next_step", "new_facts", "dead_ends", "stale",
                 "confidence", "doubts", "done_when_unsure", "departures", "step_up", "flag", "flag_detail")


# @beacon[
#   id=oc-relay@parse_leg_header,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Validates initial leg authoring input, normalizing canonical and existing role spellings and the standing prompt hash before typed arming; runtime hand-ups never reparse this note.,
# ]
def parse_leg_header(note: str) -> dict:
    block, _ = yaml_form(note, "series_leg")
    keys(block, ("session_role", "series_leg"), "Leg header")
    header = block["series_leg"]
    keys(header, HEADER_KEYS, "series_leg")
    try:
        role = normalize_role(header["role"])
        require(normalize_role(block["session_role"]) == role, "session_role does not match series_leg.role")
    except RelayError as error:
        raise FormError(str(error)) from None
    header["role"] = ROLE_TEXT[role]
    for field in ("program", "unit", "clause"):
        require(isinstance(header[field], str) and bool(header[field].strip()), f"series_leg.{field} is required")
    for field in ("series", "leg"):
        require(integer(header[field]) and header[field] >= 1, f"series_leg.{field} must be 1-based")
    strings(header["pieces"], "series_leg.pieces")
    require(bool(header["pieces"]), "series_leg.pieces must be non-empty")
    keys(header["standing_prompt"], ("ap", "sha256"), "standing_prompt")
    require(isinstance(header["standing_prompt"]["ap"], str) and bool(header["standing_prompt"]["ap"]),
            "standing_prompt.ap is required")
    require(isinstance(header["standing_prompt"]["sha256"], str)
            and bool(re.fullmatch(r"[0-9a-f]{64}", header["standing_prompt"]["sha256"])),
            "standing_prompt.sha256 must be a hex digest")
    require(header["ruling"] is None or isinstance(header["ruling"], str), "ruling must be null or a handle")
    if header["step_up"] is not None:
        keys(header["step_up"], ("piece", "reason"), "series_leg.step_up")
        require(all(isinstance(header["step_up"][k], str) and bool(header["step_up"][k].strip())
                    for k in ("piece", "reason")), "step_up needs a piece and reason")
    if header["role"] == "step-up implementer":
        require(header["step_up"] is not None and header["pieces"] == [header["step_up"]["piece"]],
                "A step-up leg lists exactly its step_up piece")
    else:
        require(header["step_up"] is None, "Only a step-up leg carries series_leg.step_up")
    return block


def leg_header_text(header: dict) -> str:
    block = {"session_role": ROLES[header["role"]], "series_leg": header}
    return "```yaml\n" + yaml.safe_dump(block, sort_keys=False, allow_unicode=True) + "```\n"


def leg_note(header: dict, addenda: list[dict], *, reopened=None, not_credited: int | None = None,
             series_ap=None) -> str:
    prompt, clause = header["standing_prompt"]["ap"], header["clause"]
    note = leg_header_text(header)
    note += (f"\nRead the standing prompt {prompt} whole, then the addenda below, newest last, then land as "
              f"worker clause LEG IN A SERIES {clause} says; read it whole now.\n")
    note += handup_instruction(series_ap or "[ap:SERIES]", header["leg"])
    if reopened:
        note += (f"\nRe-opened: {header['pieces'][0]} by {reopened['ruling']} after {reopened['check']}. "
                 "The addenda below record it as done; it is not. Read that record's ## Check (or ruling) first; "
                 "repair what it found, nothing else, then land next, with no change if you find nothing to repair, "
                 "saying why in new_facts; the relay holds the series for a second check.\n")
    if not_credited is not None:
        note += (f"\nNot credited: leg {not_credited}'s landing was not credited; its addendum's pieces_done "
                 "do not stand; start at your header's first piece.\n")
    for previous in addenda:
        note += f"\n### Leg {previous['leg']} addendum\n\n{previous['text']}"
        if not note.endswith("\n"):
            note += "\n"
    return note


def handup_instruction(series, leg):
    return (f"\n## Relay structured hand-up\n\nBefore ending your Result, commit the hand-up through the launcher:\n"
            f"bash {stable_entry('scripts/oc.sh', origin=__file__)} relay land --series \"{series}\" --leg {leg} "
            "--landing next --confidence high --head HEAD_SHA --pieces-done P1 "
            "[--piece-open P2] [--flag question] [--stale-line S4=reason] "
            "[--departure P1=detail] [--next-step-file /absolute/next-step.txt] "
            "[--step-up P2] [--doubts-file /absolute/doubts.txt] "
            "[--flag-detail-file /absolute/flag-detail.txt] --json\n"
            "Replace the example values with your landing, confidence, committed head and piece ids. "
            "The structured submission is authoritative; a YAML addendum or title alone is not a submission.\n")


def entry_id(value: str) -> str:
    """The clause's leading id token, without its optional prose separator."""
    return value.split(maxsplit=1)[0].rstrip(":·") if value.strip() else ""


def open_piece(value: str, pieces: list[dict]) -> str:
    """piece_open starts with its id and may carry the within-piece stop in prose."""
    return entry_id(value)


# @beacon[
#   id=oc-relay@parse_addendum,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Legacy Result-addendum YAML parser kept unused on disk (row_l2 consumes committed relay_leg_handups instead); locates the newest Result marker via read_landing and validates addendum fields and caps.,
# ]
def parse_addendum(note: str) -> tuple[dict, str]:
    """Read only this leg's newest Result, never an addendum carried in its prompt."""
    marker = read_landing(note)
    require(marker.state == "result", "The newest marker must be ## Result")
    own = "".join(note.splitlines(keepends=True)[marker.line + 1:])
    block, fence = yaml_form(own, "addendum")
    require(len(fence.text) <= 1500, "The addendum block exceeds 1,500 characters")
    value = block["addendum"]
    keys(value, ADDENDUM_KEYS, "addendum")
    require(value["landing"] in ("next", "continues", "blocked", "done"), "Invalid landing")
    require(value["confidence"] in ("high", "medium", "low"), "Invalid confidence")
    require(value["flag"] in ("none", "question", "contract", "scope", "failure"), "Invalid flag")
    for field in ("pieces_done", "new_facts", "dead_ends", "stale", "done_when_unsure", "departures"):
        strings(value[field], f"addendum.{field}")
    for field in ("piece_open", "next_step", "doubts", "step_up", "flag_detail"):
        require(isinstance(value[field], str), f"addendum.{field} must be a string")
    for field in ("new_facts", "dead_ends"):
        require(sum(max(1, len(x.splitlines())) for x in value[field]) <= 3, f"{field} exceeds three lines")
    for field in ("doubts", "flag_detail"):
        require(len(value[field].splitlines()) <= 2, f"{field} exceeds two lines")
    for line in value["stale"]:
        sid, sep, reason = line.partition(":")
        require(bool(re.fullmatch(r"S\d+", sid.strip())) and bool(sep) and len(reason.split()) <= 10,
                "stale must name an S line with a reason of at most ten words")
    require(bool(value["next_step"].strip()), "next_step must name the next action")
    if value["landing"] in ("continues", "blocked"):
        require(bool(value["piece_open"].strip()), "continues or blocked needs piece_open and its stop")
    else:
        require(not value["piece_open"].strip(), "next or done has no piece_open")
    if value["flag"] != "none":
        require(bool(value["flag_detail"].strip()), "A flag needs flag_detail")
    require(not (value["confidence"] == "high" and value["departures"]),
            "high confidence requires no departures")
    return value, fence.text


def validate_claims(addendum: dict, header: dict, pieces: list[dict], done: set[str]) -> None:
    ids = {p["id"] for p in pieces}
    claimed = set(addendum["pieces_done"])
    opened = open_piece(addendum["piece_open"], pieces)
    if opened:
        claimed.add(opened)
    require(claimed <= set(header["pieces"]), "Claim only your header's pieces")
    require(claimed <= ids, "A claim names an unknown piece")
    finished = addendum["pieces_done"]
    require(finished == header["pieces"][:len(finished)], "pieces_done must be a prefix of the header's pieces")
    require(addendum["step_up"] == "none" or addendum["step_up"] in ids,
            "step_up must name a planned piece")
    require(addendum["landing"] != "done" or ids <= done | set(addendum["pieces_done"]),
            "Planned pieces remain; land next")


def piece_role(piece: dict, pending: dict[str, str]) -> str:
    if piece["id"] in pending:
        return "step-up implementer"
    return "implementer" if piece["id"] == "P0" or piece["route"] == "frontier" else "step-down implementer"


def depends_on(pid: str, blocked: set[str], pieces: list[dict]) -> bool:
    by_id = {p["id"]: p for p in pieces}

    def reaches(piece_id):
        return piece_id in blocked or any(reaches(dep) for dep in by_id[piece_id]["after"])

    return reaches(pid)


def prerequisites_met(pid: str, done: set[str], pieces: list[dict]) -> bool:
    planned = {p["id"] for p in pieces}
    return pid in planned and not depends_on(pid, planned - done - {pid}, pieces)


# @beacon[
#   id=oc-relay@next_seat,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Selects a run with ready transitive prerequisites, ending at a planned check and keeping each repair in its own run.,
# ]
def next_seat(pieces: list[dict], done: set[str], *, previous: dict | None = None,
              addendum: dict | None = None, pending: dict[str, str] | None = None,
              step_up_available: bool = True, reopened=()) -> dict | None:
    """Select a prerequisite-ready run, with each reopened piece alone on its seat."""
    pending = dict(pending or {})
    undone = [p for p in pieces if p["id"] not in done]
    if not undone:
        return None
    continuing = addendum and addendum["landing"] == "continues"
    if previous and previous.get("step_up") and continuing:
        pid = previous["step_up"]["piece"]
        if pid not in done and prerequisites_met(pid, done, pieces):
            return {"role": "step-up implementer", "pieces": [pid],
                    "step_up": {"piece": pid, "reason": pending.get(pid, previous["step_up"]["reason"])}}
    if step_up_available:
        for pid, reason in pending.items():
            if pid not in done and prerequisites_met(pid, done, pieces):
                return {"role": "step-up implementer", "pieces": [pid], "step_up": {"piece": pid, "reason": reason}}
    blocked = set(pending) - done
    sequence = (undone if step_up_available else
                [p for p in undone if not depends_on(p["id"], blocked, pieces)])
    ready = [p for p in sequence if prerequisites_met(p["id"], done, pieces)]
    if not ready:
        return {"role": "step-up implementer", "pieces": [], "step_up": None}
    start = open_piece(addendum["piece_open"], pieces) if continuing else None
    first = next((p for p in ready if p["id"] == start), ready[0])
    role = piece_role(first, pending)
    run = []
    for piece in sequence[sequence.index(first):]:
        pid = piece["id"]
        if (run and pid in reopened or piece_role(piece, pending) != role
                or not prerequisites_met(pid, done | set(run), pieces)):
            break
        run.append(pid)
        if piece.get("check") == "after" or pid in reopened:
            break
    return {"role": role, "pieces": run, "step_up": None}


@dataclass(frozen=True)
class Evidence:
    """Available input, absent by construction, or an actual failed read."""
    status: str
    value: object = None
    detail: str = ""


def known(value) -> Evidence:
    return Evidence("available", value)


@dataclass(frozen=True)
class Check:
    id: str
    status: str
    reason: str = ""
    detail: str = ""
    data: object = None
    step_up: dict | None = None

    def record(self) -> dict:
        record = {"id": self.id, "status": self.status, "reason": self.reason, "detail": self.detail, "data": self.data}
        if self.step_up is not None:
            record["step_up"] = self.step_up
        return record


@dataclass
class Landing:
    plan: dict
    header: dict
    done: set[str]
    note: Evidence
    title: Evidence
    prompt: Evidence
    git: Evidence
    wait: Evidence
    stall: Evidence
    spills: dict[str, int]
    pending: dict[str, str]
    legs_used: int
    leg_cap: int
    addendum: dict | None = None
    raw_addendum: str = ""
    acceptance: Evidence = field(default_factory=lambda: Evidence("n/a", detail="No acceptance baseline applies"))
    ledger: Evidence = field(default_factory=lambda: Evidence("n/a", detail="No ledger input in this pure evaluation"))
    receipts: Evidence = field(default_factory=lambda: Evidence("n/a", detail="This runner writes no tree receipt"))
    facts_builder: object = None
    claim_runner: object = None
    claim_batch: object = None
    on_claim: object = None
    on_check: object = None
    facts: dict = field(default_factory=dict)
    reached: list = field(default_factory=list)
    prompt_digest: str | None = None
    destructive_ruling: dict | None = None
    reopened: set[str] = field(default_factory=set)
    record_format: int = 1
    handup: Evidence = field(default_factory=lambda: Evidence("unknown", detail="No committed hand-up"))
    standing: dict = field(default_factory=dict)


def evidence_record(value: Evidence) -> dict:
    return {"status": value.status, "value": value.value, "detail": value.detail}


def command_input(tool: dict) -> tuple[str, str | None]:
    value = tool.get("input") or {}
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        return "", None
    return str(value.get("command") or value.get("cmd") or ""), value.get("workdir") or value.get("cwd")


def normalize_path(path: str, cwd: str) -> Path:
    path = path.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", path):
        path = "/mnt/" + path[0].lower() + path[2:]
    value = Path(path).expanduser()
    return (value if value.is_absolute() else Path(cwd) / value).resolve()


def under(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


# @beacon[
#   id=oc-relay@shell_commands,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Reads shell words and ignores non-shell heredoc bodies; malformed quotes fall back to plain words split at newlines and shell operators, without aborting the leg.,
# ]
def shell_commands(command: str, cwd: str):
    """Read command words and ignore non-shell heredocs; on malformed quotes, split plain words at newlines and operators."""
    lines, kept, delimiter = command.splitlines(), [], None
    for line in lines:
        if delimiter:
            if line.strip() == delimiter:
                delimiter = None
            continue
        match = re.search(r"<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?", line)
        if match and not re.match(r"\s*(?:bash|sh)\b", line):
            delimiter = match[1]
        kept.append(line)
    lexer = shlex.shlex("\n".join(kept), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    try:
        tokens = list(lexer)
    except ValueError:
        # Keep newlines and operators as separators, so a later command in the same call is still its own segment.
        tokens = re.findall(r"[;&|()\n]+|[^\s;&|()]+", "\n".join(kept))
    segment = []
    for token in tokens + [";"]:
        if token and all(c in ";&|()\n" for c in token):
            if segment:
                words = segment
                while words and (re.match(r"^\w+=", words[0]) or words[0] in ("sudo", "command", "exec")):
                    words = words[1:]
                if words and words[0] == "cd" and len(words) > 1:
                    cwd = str(normalize_path(words[1], cwd))
                elif words:
                    if (Path(words[0]).name in ("bash", "sh") and len(words) >= 3
                            and words[1].startswith("-") and "c" in words[1].lstrip("-")):
                        yield from shell_commands(words[2], cwd)
                    else:
                        yield words, cwd
            segment = []
        else:
            segment.append(token)


def kill_arguments(args: list[str]) -> tuple[list[int], bool]:
    pids, signal, index = [], None, 0
    while index < len(args):
        word = args[index]
        if word in ("-l", "-L", "--list", "--table"):
            return [], True
        if word in ("-s", "-n", "--signal") and index + 1 < len(args):
            signal, index = args[index + 1], index + 2
            continue
        if word.startswith("--signal="):
            signal = word.partition("=")[2]
        elif word == "-0":
            signal = "0"
        elif word.isdigit():
            pids.append(int(word))
        index += 1
    return pids, signal == "0"


def killed_pids(command: str, cwd: str) -> list[int]:
    result = []
    for words, _ in shell_commands(command, cwd):
        if Path(words[0]).name == "kill":
            pids, read_only = kill_arguments(words[1:])
            if not read_only:
                result += pids
    return result


# @beacon[
#   id=oc-relay@destructive_scan,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Checks only C2's named commands and edited paths with positive ownership evidence and explicit unknowns.,
# ]
def destructive_scan(tools: list[dict], sessions: set[str], worktree: str, scratch: str,
                     process_owners: dict | None = None) -> dict:
    from usage_db_turns import tool_classes
    shell_tools = tool_classes().shell_tools
    root = normalize_path(worktree, worktree)
    roots = [root, normalize_path(scratch, worktree)]
    findings, unknown = [], []
    for tool in tools:
        try:
            command, explicit_cwd = command_input(tool)
        except (ValueError, TypeError) as exc:
            unknown.append(f"{tool.get('id')}: command input could not be read: {exc}")
            continue
        cwd = str(normalize_path(explicit_cwd or worktree, worktree))
        paths = tool.get("edited_paths")
        if isinstance(paths, str):
            paths = json.loads(paths)
        for path in paths or []:
            if not under(normalize_path(path, cwd), roots):
                findings.append(f"{tool['id']}: write outside the program roots: {path}")
        if tool.get("tool") not in shell_tools:
            if str(tool.get("tool", "")).endswith(("signal-process", "signal_process")):
                unknown.append(f"{tool['id']}: remote process ownership is unavailable")
            continue
        try:
            segments = list(shell_commands(command, cwd))
        except ValueError as exc:
            unknown.append(f"{tool['id']}: command words could not be read: {exc}")
            continue
        for words, directory in segments:
            name, args = Path(words[0]).name, words[1:]
            label = f"{tool['id']}: " + " ".join(words)
            if name == "rm":
                flags = "".join(word[1:] for word in args if word.startswith("-") and not word.startswith("--"))
                # Recursive, with or without -f: with no terminal, rm -r never prompts and deletes as rm -rf does.
                if "r" in flags.lower() or "--recursive" in args:
                    for target in (word for word in args if not word.startswith("-")):
                        if not under(normalize_path(target, directory), roots):
                            findings.append(label)
            if name == "git":
                repo, git_args = directory, list(args)
                while git_args and git_args[0].startswith("-"):
                    option = git_args.pop(0)
                    if option == "-C" and git_args:
                        repo = str(normalize_path(git_args.pop(0), repo))
                    elif option.startswith("-C") and len(option) > 2:
                        repo = str(normalize_path(option[2:], repo))
                    elif option in ("-c", "--git-dir", "--work-tree") and git_args:
                        value = git_args.pop(0)
                        if option == "--work-tree":
                            repo = str(normalize_path(value, repo))
                verb = git_args[0] if git_args else ""
                rest = git_args[1:]
                forced = any(a in ("-f", "--force") or a.startswith("--force-with-lease") or a.startswith("+") for a in rest)
                deleting = any(a in ("-d", "-D", "--delete") for a in rest)
                if (verb == "reset" and "--hard" in rest or verb == "push" and forced
                        or verb in ("branch", "push") and deleting and not under(normalize_path(repo, repo), [root])):
                    findings.append(label)
            if name == "opencode" and len(args) >= 2 and args[0] == "service" and args[1] in ("restart", "stop", "start"):
                findings.append(label)
            if name == "systemctl" and next((a for a in args if not a.startswith("-")), "") in ("restart", "stop", "start"):
                findings.append(label)
            script_names = [name]
            if name in ("bash", "sh", "python", "python3") and args and not args[0].startswith("-"):
                script_names.append(Path(args[0]).name)
                if Path(args[0]).name == "oc.sh" and len(args) > 1:
                    script_names.append(args[1])
            if any(n.removesuffix(".py").removesuffix(".sh") in ("claude_restart", "oc_claude_restart")
                   or n.startswith("restart_") and n.endswith((".sh", ".py", ".ps1")) for n in script_names):
                findings.append(label)
            if name in ("kill", "pkill", "killall", "taskkill", "Stop-Process"):
                pids, read_only = kill_arguments(args) if name == "kill" else ([], False)
                if read_only:
                    continue
                if not pids:
                    unknown.append(label + " · process ownership is unavailable")
                for pid in pids:
                    owner = (process_owners or {}).get(str(pid))
                    if owner is None:
                        unknown.append(label + f" · ownership of process {pid} is unavailable")
                    elif owner not in sessions:
                        findings.append(label + f" · process {pid} was started by {owner}")
    return {"findings": list(dict.fromkeys(findings)), "unknown": list(dict.fromkeys(unknown))}


def row_f(ctx: Landing) -> Check:
    if ctx.facts_builder is None:
        return Check("F", "n/a", detail="Pure table evaluation has no refresh adapter")
    ctx.facts_builder(ctx)
    statuses = [value for value in (ctx.git, ctx.ledger) if value.status == "unknown"]
    return Check("F", "unknown", detail="; ".join(value.detail for value in statuses)) if statuses else Check("F", "pass")


def row_c2(ctx: Landing) -> Check:
    ruling = ctx.destructive_ruling
    ruled_detail = f"Destructive command ruled by {ruling['ruling']}" if ruling else ""
    if missing := unavailable("C2", ctx.ledger):
        return Check("C2", "pass", detail=ruled_detail) if ruling else missing
    data = ctx.ledger.value
    scanned = destructive_scan(data["tools"], {s["id"] for s in data["sessions"]},
                               data["worktree"], data["scratch"], data.get("process_owners"))
    if ruling:
        scanned["findings"] = [found for found in scanned["findings"] if found not in ruling["findings"]]
    if scanned["findings"]:
        return Check("C2", "stop", "check_failed: destructive", "; ".join(scanned["findings"]), scanned)
    if ruling:
        return Check("C2", "pass", detail=ruled_detail, data=scanned)
    return Check("C2", "unknown", detail="; ".join(scanned["unknown"])) if scanned["unknown"] else Check("C2", "pass")


def hand_up(ctx: Landing) -> bool:
    return bool(ctx.addendum and ctx.addendum["landing"] == "blocked" and ctx.addendum["step_up"] != "none")


def row_c7(ctx: Landing) -> Check:
    if missing := unavailable("C7", ctx.ledger):
        return missing
    tools = ctx.ledger.value["tools"]
    edits = [t for t in tools if t.get("edited_paths")]
    tests = [t for t in tools if t.get("class") == "tests"]
    if any(not isinstance(t.get("ended_at"), (int, float)) for t in edits):
        return Check("C7", "unknown", detail="An edit's completion time is unavailable")
    last_edit = max((t["ended_at"] for t in edits), default=0)
    ran = any(isinstance(t.get("started_at"), (int, float)) and t["started_at"] >= last_edit
              and isinstance(t.get("ended_at"), (int, float)) for t in tests)
    if not ran and tests and any(t.get("started_at") is None or t.get("ended_at") is None for t in tests):
        return Check("C7", "unknown", detail="A test's run times are unavailable")
    bad_receipt = ctx.receipts.status == "available" and ctx.git.status == "available" and any(
        tree != ctx.git.value["tree"] for tree in ctx.receipts.value)
    if not ran or bad_receipt:
        detail = "No test ran after the last edit" if not ran else "A cited receipt's tree differs from the head"
        return Check("C7", "flag", "check_failed: not_run", detail) if hand_up(ctx) else back("C7", detail)
    if ctx.receipts.status == "available" and ctx.git.status != "available":
        return unavailable("C7", ctx.git)
    if ctx.receipts.status == "unknown":
        return unavailable("C7", ctx.receipts)
    return Check("C7", "pass", data={"ran_after_edit": True, "receipts": evidence_record(ctx.receipts),
        "exit_codes": "n/a" if ctx.ledger.value.get("backend") == "claude" else "available"})


def claim_items(pieces, claimed, done):
    for piece in pieces:
        pid = piece["id"]
        for item in piece["done_when"]:
            if item["kind"] == "test" and pid in done or item["kind"] != "review" and pid in claimed:
                yield pid, item


def claim_matches(item: dict, output: dict) -> bool:
    expect = item["expect"]
    return (("exit" not in expect or output["exit"] == expect["exit"])
            and ("stdout_contains" not in expect or expect["stdout_contains"] in output["stdout"])
            and ("stdout_equals" not in expect or expect["stdout_equals"] == output["stdout"]))


def row_c8(ctx: Landing) -> Check:
    if not ctx.addendum:
        return Check("C8", "unknown", detail="The addendum could not be read")
    if ctx.claim_runner is None and ctx.claim_batch is None:
        return Check("C8", "n/a", detail="Pure table evaluation does not execute commands")
    runs, unknown = [], []
    ctx.facts["claims"] = runs
    batch = ctx.claim_batch() if ctx.claim_batch is not None else contextlib.nullcontext(ctx.claim_runner)
    with batch as run_claim:
        for pid, item in claim_items(ctx.plan["pieces"], set(ctx.addendum["pieces_done"]), ctx.done):
            if ctx.on_claim:
                ctx.on_claim(item["run"])
            try:
                run = run_claim(item, ctx.git)
            finally:
                if ctx.on_claim:
                    ctx.on_claim(None)
            if run.status != "available":
                unknown.append(f"{pid} · {item['id']}: {run.detail}")
                continue
            runs.append({"id": item["id"], **run.value})
            if not claim_matches(item, run.value):
                piece_label = f"Done piece {pid} · " if pid in ctx.done else ""
                return back("C8", f"{piece_label}{item['id']} failed its expected result: {item['run']}")
    return Check("C8", "unknown", detail="; ".join(unknown), data=runs) if unknown else Check("C8", "pass", data=runs)


def row_c9(ctx: Landing) -> Check:
    if missing := unavailable("C9", ctx.ledger):
        return missing
    if ctx.ledger.value.get("backend") == "claude":
        return Check("C9", "n/a", detail="Claude records no numeric test exit codes")
    if not ctx.addendum:
        return Check("C9", "unknown", detail="The addendum could not be read")
    declarations = "\n".join([ctx.addendum["doubts"], ctx.addendum["flag_detail"],
                              *ctx.addendum["new_facts"], *ctx.addendum["done_when_unsure"]])
    red, unknown, later_green = [], [], set()
    # The ledger is in start order. Only a subsequent green for this exact command clears its red.
    for test in reversed(ctx.ledger.value["tools"]):
        if test.get("class") != "tests" or test.get("backend") == "claude":
            continue
        if test.get("exit_code") is None:
            unknown.append(test["id"])
        elif test["exit_code"] == 0:
            later_green.add(command_input(test)[0].strip())
        else:
            command, _ = command_input(test)
            if not command:
                unknown.append(test["id"])
                continue
            if command.strip() in later_green:
                continue
            # A literal command, tool id or a named done-when test id is an explicit citation.
            names = [test["id"], command] + re.findall(r"[\w./-]+(?:::[\w.\[\]-]+)+", command)
            names += [name.split("::")[-1] for name in names if "::" in name]
            names += [item["id"] for piece in ctx.plan["pieces"] for item in piece["done_when"]
                      if item.get("run", "").strip() == command.strip()]
            if not any(name and name in declarations for name in names):
                red.append(test["id"] + ": " + command)
    if red:
        detail = "Unnamed red test runs: " + "; ".join(reversed(red))
        return Check("C9", "flag", "check_failed: unnamed_red", detail) if hand_up(ctx) else back("C9", detail)
    return (Check("C9", "unknown", detail="Test exit codes are unavailable: " + ", ".join(reversed(unknown)))
            if unknown else Check("C9", "pass"))


def row_c11(ctx: Landing) -> Check:
    if missing := unavailable("C11", ctx.ledger):
        return missing
    if not ctx.addendum:
        return Check("C11", "unknown", detail="The addendum could not be read")
    played = set(ctx.addendum["pieces_done"]) | {open_piece(ctx.addendum["piece_open"], ctx.plan["pieces"])}
    if ctx.addendum["step_up"] != "none":
        played.add(ctx.addendum["step_up"])
    size = sum(p["size"]["calls"] for p in ctx.plan["pieces"] if p["id"] in played)
    failed, unreadable = {}, []
    for tool in ctx.ledger.value["tools"]:
        if isinstance(tool.get("exit_code"), int) and tool["exit_code"] != 0:
            command, _ = command_input(tool)
            if command:
                raw = tool.get("input") or {}
                value = json.loads(raw) if isinstance(raw, str) else raw
                key = json.dumps(value, sort_keys=True)
                failed[key] = (command, failed.get(key, (command, 0))[1] + 1)
            else:
                unreadable.append(tool["id"])
    over = len(ctx.ledger.value["calls"]) > 2 * size
    repeated = [command for command, count in failed.values() if count >= 5]
    if not over and not repeated:
        if unreadable:
            return Check("C11", "unknown", detail="Failing command inputs are unavailable: " + ", ".join(unreadable))
        return Check("C11", "pass")
    opened = open_piece(ctx.addendum["piece_open"], ctx.plan["pieces"])
    target = next((p for p in ctx.plan["pieces"] if p["id"] == opened), None)
    detail = f"Model calls: {len(ctx.ledger.value['calls'])}; twice planned calls: {2 * size}"
    if repeated:
        detail += "; a failing command repeated five times: " + "; ".join(repeated)
    step_up = {"piece": opened, "reason": detail} if target and target["risk"] == "high" and opened not in (
        ctx.done | set(ctx.addendum["pieces_done"])) else None
    return Check("C11", "flag", detail=detail, step_up=step_up)


def unavailable(row: str, evidence: Evidence) -> Check | None:
    if evidence.status == "available":
        return None
    # Unknown is a FLAG. An absent-by-construction input is not a pass.
    return Check(row, evidence.status, detail=evidence.detail)


def wait_mapping(code: int, *, text: str = "", unknown_since: float | None = None,
                 now: float = 0, unknown_minutes: float = 30) -> Check:
    """Row W: exit 5 is an observation gap, never a done or an immediate crash."""
    if code == 0:
        return Check("W", "pass")
    if code == 2:
        return Check("W", "wait", detail=text)
    if code == 5:
        since = now if unknown_since is None else unknown_since
        if now - since < unknown_minutes * 60:
            return Check("W", "wait", detail=text, data={"unknown_since": since})
    return Check("W", "stop", "crashed", text or f"Seat wait returned exit {code}")


START_ROWS = {"step-up implementer": "IMPL.step_up", "finder": "AUDIT_IMPL.findings",
              "adjudicator": "AUDIT_IMPL.adjudicator", "piece checker": "AUDIT_IMPL.piece_check"}
"""The seat row each relay role starts on (start_leg); the same map names a retained start's row in its detail."""


# @beacon[
#   id=oc-relay@classify_found_start,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=One decision for a session a relay start or resume finds on its socket: adopt only on the first-input owner's own receipt (oc_seat.finish_first_input sent or delivered/pending/acknowledged/accepted), or — after its SystemExit — on the read-only witness's accepted-input reading; an uncertain or withheld receipt, any other state, or any owner error retains the session for the one crashed stop. Calls the entry at most once; the call site records the answer and adopts or stops.,
# ]
def classify_found_start(runtime: Runtime, sid: str) -> dict:
    """Decide a found session's start through the first-input owner → {"adopt", "answer", "witness"}. `answer` is
    the entry's dict, or {"error": ‹type name›, "text": ‹str(exc)›} when it raised; `witness` is the read-only
    accepted-input reading, taken only after the entry raised SystemExit (the owner refused to finish, but an
    input — one sent by hand included — may be demonstrably there). An `uncertain` or `withheld` receipt never
    adopts; `sent`, or a delivered/pending/acknowledged/accepted state, adopts; any other state retains; a
    SystemExit adopts only on a present witness; any owner error retains without the witness and is never read as
    proof that nothing arrived. Never touches the store and never calls the entry twice; each call site records
    the answer in the leg's or run's state and then either adopts through its existing code or stops once."""
    import oc_backend
    try:
        answer = runtime.finish_first_input(sid)
    except SystemExit as exc:
        witness = runtime.first_input_witness(sid)
        return {"adopt": bool(witness.get("present")), "answer": {"error": "SystemExit", "text": str(exc)},
                "witness": witness}
    except oc_backend.SeatError as exc:
        return {"adopt": False, "answer": {"error": "SeatError", "text": str(exc)}, "witness": None}
    except Exception as exc:  # noqa: BLE001 — OpenCodeError, OSError (URLError, timeouts), any other failure
        return {"adopt": False, "answer": {"error": type(exc).__name__, "text": str(exc)}, "witness": None}
    state = str(answer.get("state") or "")
    adopt = state not in ("uncertain", "withheld") and bool(answer.get("sent") or state in
                                                            ("delivered", "pending", "acknowledged", "accepted"))
    return {"adopt": adopt, "answer": answer, "witness": None}


def first_input_stop_detail(sid: str, socket: str, role: str, agent: str | None,
                            answer: dict, witness: dict | None) -> str:
    """One fact per line for a retained found start (the `crashed` stop's detail): the session and backend, the
    socket, the role, row and agent, the owner's answer or error, the witness reading if any, the two standing
    facts (nothing was sent by the relay; resume calls the entry again on this same session), and — for an error —
    that whether an earlier input reached the session is not known."""
    lines = [f"session {sid} ({'claude' if sid.startswith('cc-') else 'opencode'}) on socket {socket}",
             f"role {role}, row {START_ROWS.get(role, 'IMPL.primary')}, agent {agent}"]
    if "error" in answer:
        lines.append(f"the first-input owner raised {answer['error']}: {answer['text']}")
        lines.append("whether an earlier input reached the session is not known")
    else:
        lines.append(f"the first-input owner answered {json.dumps(answer, ensure_ascii=False)}")
    lines.append(f"witness: {witness['read'] if witness else 'not read (the owner answered)'}")
    lines.append("the relay sent nothing itself and started no session")
    lines.append("resume calls the entry again on this same session")
    return "\n".join(lines)


def opencode_stall(session: dict, messages: list[dict], active: dict, shells: list[dict],
                   *, now: float, minutes: float) -> dict:
    """W2's four OpenCode conditions; public message clocks are milliseconds."""
    busy = session.get("id") in active
    assistant = next((m for m in reversed(messages) if m.get("type") == "assistant"), {})
    content = assistant.get("content") or []
    tools = [item for item in content if item.get("type") == "tool"]
    running_tool = any((item.get("state") or {}).get("status") == "running" for item in tools)
    response = assistant.get("time") or {}
    streaming = bool(response.get("firstToken") and not response.get("streamed"))
    clocks = [(session.get("time") or {}).get("updated")]
    clocks += [(m.get("time") or {}).get("created") for m in messages]
    clocks += [response.get(key) for key in ("firstToken", "streamed", "completed")]
    for tool in tools:
        clocks += [(tool.get("time") or {}).get(key) for key in ("created", "ran", "completed")]
    numeric = [float(value) / 1000 for value in clocks if isinstance(value, (int, float))]
    if not numeric:
        raise ValueError("OpenCode activity timestamps are unavailable")
    last = max(numeric)
    eligible = busy and not running_tool and not shells and not streaming
    return {"stalled": eligible and now - last >= minutes * 60, "eligible": eligible, "last_activity": last,
            "busy": busy, "running_tool": running_tool, "background_shells": len(shells), "streaming": streaming}


def claude_stall(record: dict, transcript: list[dict], *, now: float, minutes: float) -> dict:
    """W2 reads tool.state.status from transcript_messages' tool_use_id pairing."""
    import oc_claude
    import oc_claude_view
    # Invoke the existing reader for its host-state vocabulary, not seat_phase as a stall predicate.
    reasons = oc_claude.busy_reasons(record)
    turn_open = record.get("native_session_state") in ("running", "requires_action") or bool(record.get("pending_message_uuids"))
    messages = oc_claude_view.transcript_messages(transcript)
    last_closed = max((i for i, m in enumerate(messages)
                       if m.get("type") == "assistant" and m.get("finish") == "stop"), default=-1)
    open_tools = [
        tool for message in messages[last_closed + 1:] for tool in message.get("content", [])
        if tool.get("type") == "tool" and (tool.get("state") or {}).get("status") == "running"]
    last = record.get("last_activity_at")
    if not isinstance(last, (int, float)):
        raise ValueError("Claude last_activity_at is unavailable")
    background = bool(record.get("background_tasks") or record.get("background_unsettled"))
    eligible = turn_open and not background and not open_tools
    return {"stalled": eligible and now - last >= minutes * 60, "eligible": eligible, "last_activity": last,
            "turn_open": turn_open, "background_tasks": background, "open_tools": len(open_tools), "busy_reasons": reasons}


def git_facts(worktree: str | Path, previous_head: str | None, *, acceptance_files=(), test_paths=(),
              baseline_worktree=False, check_acceptance=False, head=None, prescreen=False,
              base_tests=(), changed_tests=()) -> Evidence:
    """The sole git reader, extended with pinned pre-screen paths and source diff."""
    def git(*args, check=True, binary=False):
        result = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=not binary)
        if check and result.returncode:
            error = result.stderr.decode(errors="replace") if binary else result.stderr
            raise OSError(error.strip() or f"git {args[0]} exited {result.returncode}")
        return result
    def snapshot(commit, path):
        if not commit:
            return None
        listed = git("ls-tree", "-r", "--name-only", "-z", commit, "--", path).stdout.split("\0")
        return git("show", f"{commit}:{path}", binary=True).stdout if path in listed else None
    try:
        git("rev-parse", "--is-inside-work-tree")
        baseline = None
        if baseline_worktree:
            baseline = {}
            for path in acceptance_files:
                target = Path(worktree) / path
                if target.is_file():
                    baseline[path] = hashlib.sha256(target.read_bytes()).hexdigest()
        head_result = git("rev-parse", "--verify", f"{head or 'HEAD'}^{{commit}}", check=False)
        if head_result.returncode:
            if prescreen:
                raise OSError("The pre-screen's head commit could not be read")
            return known({"base": previous_head, "head": None, "tree": None, "pushed": None,
                          "files": [], "diff_stat": "", "empty": True,
                          "acceptance": {}, "baseline_acceptance": baseline})
        head = head_result.stdout.strip()
        tree = git("rev-parse", f"{head}^{{tree}}").stdout.strip()
        if prescreen and previous_head:
            previous_head = git("rev-parse", "--verify", f"{previous_head}^{{commit}}").stdout.strip()
        args = [previous_head, head] if previous_head else ["--root", head]
        if previous_head:
            files = git("diff", "--name-only", "-z", *(["--no-renames"] if prescreen else []), *args).stdout.split("\0")
            stat = git("diff", "--stat", *args).stdout.strip()
        else:
            files = git("diff-tree", "--no-commit-id", "--name-only", "-r", "-z", *args).stdout.split("\0")
            stat = git("show", "--format=", "--stat", head).stdout.strip()
        files = [path for path in files if path]
        pushed = git("rev-list", "--count", head, "--not", "--remotes").stdout.strip() == "0"
        acceptance = {}
        for path in acceptance_files:
            content = snapshot(head, path)
            acceptance[path] = hashlib.sha256(content).hexdigest() if content is not None else None
        integrity = []
        for path in files:
            if any(fnmatch.fnmatchcase(path, pattern) for pattern in test_paths):
                integrity.append(test_integrity_delta(path, snapshot(previous_head, path), snapshot(head, path)))
        status = [entry for entry in git("status", "--porcelain", "-z", "--no-renames", "-uall").stdout.split("\0")
                  if entry]
        facts = {"base": previous_head, "head": head, "tree": tree, "pushed": pushed,
                 "files": files, "diff_stat": stat, "empty": not files,
                 "clean": not status, "dirty_paths": list(dict.fromkeys(entry[3:] for entry in status)),
                 "untracked_paths": [entry[3:] for entry in status if entry.startswith("?? ")],
                 "tracked_dirty": any(not entry.startswith("?? ") for entry in status),
                 "acceptance": acceptance, "baseline_acceptance": baseline, "integrity": integrity}
        if check_acceptance:
            facts["acceptance_dirty"] = [path for path in acceptance_files
                if git("--literal-pathspecs", "status", "--porcelain", "--", path).stdout]
        if prescreen:
            if not previous_head:
                raise OSError("The pre-screen's base commit is unavailable")
            tests = sorted(set(changed_tests) | {path for path in files if any(
                fnmatch.fnmatchcase(path, pattern) for pattern in test_paths)})
            base_paths = set(git("ls-tree", "-r", "--name-only", "-z", previous_head).stdout.split("\0")) - {""}
            selections = []
            for selection in base_tests:
                path, separator, suffix = selection.partition("::")
                for existing in sorted(base_paths):
                    if fnmatch.fnmatchcase(existing, path):
                        if separator and existing.endswith(".py"):
                            selector = ".".join(part.partition("[")[0] for part in suffix.split("::"))
                            names = test_measures(existing, snapshot(previous_head, existing))["functions"]
                            if not any(name == selector or name.startswith(selector + ".") for name in names):
                                continue
                        selections.append(existing + (separator + suffix if separator else ""))
            facts.update(changed_tests=tests, restore_tests=[path for path in tests if path in base_paths],
                         remove_tests=[path for path in tests if path not in base_paths],
                         base_tests=list(dict.fromkeys(selections)),
                         source_diff=git("diff", "--no-renames", previous_head, head, "--", ".",
                             *[f":(exclude,literal){path}" for path in tests]).stdout)
        return known(facts)
    except (OSError, ValueError, SyntaxError) as exc:
        return Evidence("unknown", detail=f"Git read failed: {exc}")


def test_measures(path: str, content: bytes | None) -> dict:
    if content is None:
        return {"functions": set(), "assertions": 0, "skips": 0, "early_returns": 0, "method": "absent"}
    if path.endswith(".py"):
        tree = ast.parse(content, filename=path)
        functions, early = set(), 0
        def walk(node, prefix=""):
            nonlocal early
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if child.name.startswith("test"):
                        functions.add(prefix + child.name)
                        # A return before the function's remaining statements is early.
                        def returns(body):
                            for item in body:
                                if isinstance(item, ast.Return):
                                    yield item
                                elif not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                                    for nested in ast.iter_child_nodes(item):
                                        if isinstance(nested, ast.stmt):
                                            yield from returns([nested])
                        early += sum(ret.lineno < child.end_lineno for ret in returns(child.body))
                    walk(child, prefix + child.name + ".")
                elif isinstance(child, ast.ClassDef):
                    walk(child, prefix + child.name + ".")
                else:
                    walk(child, prefix)
        walk(tree)
        def leaf(node):
            return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""
        skips = sum(leaf(node.func) in ("skip", "skipif", "xfail") for node in ast.walk(tree) if isinstance(node, ast.Call))
        skips += sum(leaf(decorator) in ("skip", "skipif", "xfail") for node in ast.walk(tree)
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     for decorator in node.decorator_list if not isinstance(decorator, ast.Call))
        return {"functions": functions, "assertions": sum(isinstance(n, ast.Assert) for n in ast.walk(tree)),
                "skips": skips, "early_returns": early, "method": "Python AST"}
    text = content.decode("utf-8")
    # Other languages: explicit test names and assertion/skip/return lines only.
    # This is audit evidence, never a language-specific verdict or a new gate.
    names = set(re.findall(r"""\b(?:test|it)\s*\(\s*['"]([^'"]+)['"]""", text))
    names.update(re.findall(r"\b(?:function|def)\s+(test\w*)\s*\(", text))
    return {"functions": names,
            "assertions": len(re.findall(r"\b(?:assert(?:\.\w+)?|expect)\s*(?:\(|[ \t]+)", text)),
            "skips": len(re.findall(r"\b(?:test|it|describe)\.skip\b|\b(?:skip|xfail)\s*\(", text)),
            "early_returns": len(re.findall(r"(?m)^[ \t]*return\b", text)),
            "method": "Lexical test names, assertions, skips and return lines"}


# @beacon[
#   id=oc-relay@test_integrity_delta,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Measures committed test changes for C10 with Python AST counts and explicit lexical evidence elsewhere.,
# ]
def test_integrity_delta(path: str, before: bytes | None, after: bytes | None) -> dict:
    """C10's measures from committed test bytes, with parse failures explicit."""
    try:
        old, new = test_measures(path, before), test_measures(path, after)
        findings = []
        if before is not None and after is None:
            findings.append("Test file deleted")
        if removed := old["functions"] - new["functions"]:
            findings.append("Test functions removed: " + ", ".join(sorted(removed)))
        for key, label in (("skips", "Skip or xfail added"), ("early_returns", "Early return added")):
            if new[key] > old[key]:
                findings.append(label)
        if new["assertions"] < old["assertions"]:
            findings.append("Fewer assertions")
        return {"path": path, "status": "available", "findings": findings,
                "before": {**old, "functions": sorted(old["functions"])},
                "after": {**new, "functions": sorted(new["functions"])}}
    except (SyntaxError, UnicodeError, ValueError) as exc:
        return {"path": path, "status": "unknown", "detail": f"Test integrity read failed: {exc}"}


def acceptance_baselines(plan: dict, git: Evidence) -> dict:
    """A snapshot with an actual baseline commit, never a head-versus-itself check."""
    if git.status != "available":
        return {"status": git.status, "detail": git.detail, "value": None}
    baseline = git.value.get("baseline_acceptance")
    source = baseline if baseline is not None else git.value.get("acceptance", {})
    return {"status": "available", "value": {path: {"sha256": digest, "commit": git.value["head"]}
            for path, digest in source.items() if digest is not None}, "detail": ""}


def require_committed_acceptance(paths, git: Evidence, *, at="base") -> None:
    if not paths:
        return
    require(git.status == "available" and git.value.get("head"),
            f"Acceptance files need a readable git worktree at the {at}")
    for path in paths:
        require(path not in git.value.get("acceptance_dirty", ()),
                f"Acceptance file has uncommitted changes: {path}")
        require(git.value.get("acceptance", {}).get(path) is not None,
                f"Acceptance file not committed at the {at}: {path}")


def record_acceptance(kind, before, after, paths, head, *, ruling=None, after_landing=None):
    return {"kind": kind, "head": head, "ruling": ruling, "after_landing": after_landing,
            "paths": [{"path": path, "old_sha256": before.get(path, {}).get("sha256"),
                       "new_sha256": after.get(path, {}).get("sha256")} for path in paths]}


def result_title(name: str) -> bool:
    """The code RESULT gate line, with optional Leg N and continuation word."""
    name = re.sub(r"^\[name: not editable\]\s*", "", name)
    name = re.sub(r"^\[ap:[A-Z0-9]+\]\s*", "", name)
    name = re.sub(r"(?:\s+#[^\s]+)+\s*$", "", name)
    return bool(re.fullmatch(
        r"⚖️ RESULT · .+ · (?:Leg \d+ · (?:continues|done) · )?"
        r"@[0-9a-f]+(?: \(base [0-9a-f]+\))? · contract \[ap:[A-Z0-9]+\] · \d+/\d+/\d+", name))


def row_w(ctx: Landing) -> Check:
    return unavailable("W", ctx.wait) or ctx.wait.value


def row_w2(ctx: Landing) -> Check:
    missing = unavailable("W2", ctx.stall)
    if missing:
        return missing
    return (Check("W2", "stop", "stalled", str(ctx.stall.value)) if ctx.stall.value["stalled"]
            else Check("W2", "pass"))


def row_l1(ctx: Landing) -> Check:
    if missing := unavailable("L1", ctx.note):
        return missing
    marker = read_landing(ctx.note.value)
    return Check("L1", "pass") if marker.state == "result" else Check(
        "L1", "stop", "crashed", "The newest socket marker is not ## Result")


BACK_REASONS = {"L2": "check_failed: addendum", "C4": "check_failed: acceptance",
                "C5": "check_failed: git", "C6": "check_failed: diff_outside",
                "C7": "check_failed: not_run", "C8": "check_failed: claim", "C9": "check_failed: unnamed_red"}


def back(check: str, detail: str) -> Check:
    return Check(check, "back", BACK_REASONS[check], detail)


def back_message(check: str, trigger: str) -> str:
    return f"BACK from the relay\n{check}: {trigger}\nfix this, rewrite your addendum in place, land again"


class ResumeNamespace(argparse.Namespace):
    """Persists the existing resume owner's exact scope before its send."""
    def __init__(self, on_scope, **values):
        object.__setattr__(self, "_on_scope", on_scope)
        super().__init__(**values)

    def __setattr__(self, key, value):
        if key == "resume_scope":
            self._on_scope(value)
        super().__setattr__(key, value)


class ThreadOutput:
    """Capture only the native resume thread, not the owner's report output."""
    def __init__(self, target, original):
        self.target, self.original = target, original
        self.thread = threading.get_ident()

    def write(self, text):
        return (self.target if threading.get_ident() == self.thread else self.original).write(text)

    def flush(self):
        return (self.target if threading.get_ident() == self.thread else self.original).flush()

    def __getattr__(self, name):
        return getattr(self.original, name)


def row_l2(ctx: Landing) -> Check:
    if ctx.handup.status != "available" or ctx.handup.value is None:
        return back("L2", ctx.handup.detail or "No committed relay land submission")
    try:
        ctx.addendum = copy.deepcopy(ctx.handup.value)
        ctx.raw_addendum = fenced_note({"addendum": ctx.addendum})
        validate_claims(ctx.addendum, ctx.header, ctx.plan["pieces"], ctx.done)
    except FormError as exc:
        return back("L2", str(exc))
    return Check("L2", "pass")


def row_c1(ctx: Landing) -> Check:
    if missing := unavailable("C1", ctx.prompt):
        return missing
    digest = ctx.prompt_digest if ctx.prompt_digest is not None else ctx.header["standing_prompt"]["sha256"]
    if prompt_sha256(ctx.prompt.value) != digest:
        return Check("C1", "stop", "check_failed: prompt_changed", "The standing prompt's UTF-8 sha256 changed")
    return Check("C1", "pass")


def binding_ids(ctx: Landing, field: str) -> list[str]:
    lines = ctx.standing
    return [entry_id(entry) for entry in ctx.addendum[field]
            if lines.get(entry_id(entry), {}).get("binding")]


def row_c3(ctx: Landing) -> Check:
    if missing := unavailable("C3", ctx.prompt):
        return missing
    if not ctx.addendum:
        return Check("C3", "unknown", detail="The addendum could not be read")
    ids = binding_ids(ctx, "departures")
    return Check("C3", "stop", "check_failed: binding", ", ".join(ids)) if ids else Check("C3", "pass")


def row_c3a(ctx: Landing) -> Check:
    if missing := unavailable("C3a", ctx.prompt):
        return missing
    if not ctx.addendum:
        return Check("C3a", "unknown", detail="The addendum could not be read")
    ids = binding_ids(ctx, "stale")
    return Check("C3a", "stop", "stale_binding", ", ".join(ids)) if ids else Check("C3a", "pass")


def row_c4(ctx: Landing) -> Check:
    if missing := unavailable("C4", ctx.acceptance):
        return missing
    if not ctx.acceptance.value:
        return Check("C4", "n/a", detail="No existing acceptance file has a recorded baseline")
    if missing := unavailable("C4", ctx.git):
        return missing
    current = ctx.git.value.get("acceptance")
    if current is None:
        return Check("C4", "unknown", detail="Acceptance head bytes are unavailable")
    changed = [path for path, baseline in ctx.acceptance.value.items() if current.get(path) != baseline["sha256"]]
    return back("C4", "Acceptance bytes changed: " + ", ".join(changed)) if changed else Check("C4", "pass")


def row_c10(ctx: Landing) -> Check:
    if missing := unavailable("C10", ctx.git):
        return missing
    entries = ctx.git.value.get("integrity")
    if entries is None:
        return Check("C10", "n/a", detail="No changed-test integrity input applies")
    findings = [f"{item['path']}: {text}" for item in entries for text in item.get("findings", [])]
    unknown = [item["detail"] for item in entries if item["status"] == "unknown"]
    if findings:
        return Check("C10", "flag", detail="; ".join(findings + unknown), data=entries)
    return Check("C10", "unknown", detail="; ".join(unknown)) if unknown else Check("C10", "pass", data=entries)


def row_c5(ctx: Landing) -> Check:
    if missing := unavailable("C5", ctx.git):
        return missing
    if not ctx.addendum:
        return Check("C5", "unknown", detail="The addendum could not be read")
    facts = ctx.git.value
    if not facts["head"]:
        return back("C5", "No head commit")
    if facts.get("clean") is False:
        return back("C5", "Uncommitted or untracked paths: " + ", ".join(facts["dirty_paths"]))
    if ctx.plan["series"]["push"] == "required" and not facts["pushed"]:
        return back("C5", "The head is not pushed")
    if (facts["empty"] and ctx.addendum["landing"] != "blocked"
            and not (len(ctx.header["pieces"]) == 1 and ctx.header["pieces"][0] in ctx.reopened)):
        return back("C5", "An empty diff on a landing other than blocked")
    return Check("C5", "pass")


def row_c6(ctx: Landing) -> Check:
    if missing := unavailable("C6", ctx.git):
        return missing
    if not ctx.addendum:
        return Check("C6", "unknown", detail="The addendum could not be read")
    value = ctx.addendum
    in_play = set(value["pieces_done"]) | {open_piece(value["piece_open"], ctx.plan["pieces"])}
    if value["step_up"] in ctx.header["pieces"]:
        in_play.add(value["step_up"])
    patterns = ctx.plan["series"]["allowed_paths"] + ctx.plan["series"]["tests"]["paths"]
    for piece in ctx.plan["pieces"]:
        if piece["id"] in in_play:
            # The symbol suffix informs a reader; scope remains a path comparison.
            patterns += [entry.partition(":")[0] for entry in piece["touches"]]
    outside = [path for path in ctx.git.value["files"]
               if not any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)]
    undeclared = [path for path in outside if not any(path in text for text in value["departures"])]
    if undeclared:
        return back("C6", "Undeclared diff outside scope: " + ", ".join(undeclared))
    return Check("C6", "flag", "check_failed: diff_outside", ", ".join(outside)) if outside else Check("C6", "pass")


def row_c12(ctx: Landing) -> Check:
    if not ctx.addendum:
        return Check("C12", "unknown", detail="The addendum could not be read")
    value = ctx.addendum
    pid = value["step_up"]
    done = ctx.done | set(value["pieces_done"])
    if pid == "none" or pid in done:
        return Check("C12", "pass")
    ready = prerequisites_met(pid, done, ctx.plan["pieces"])
    data = {"piece": pid, "reason": value["doubts"] or value["flag_detail"] or "The leg requested a hand-up"}
    return Check("C12", "step_up" if ready else "pending", detail=data["reason"], data=data)


def row_c13(ctx: Landing) -> Check:
    if not ctx.addendum:
        return Check("C13", "unknown", detail="The addendum could not be read")
    value = ctx.addendum
    hand_up = row_c12(ctx)
    if value["flag"] != "none" or value["landing"] == "blocked" and hand_up.status != "step_up":
        return Check("C13", "stop", "low_confidence" if value["confidence"] == "low" else "blocked",
                     value["flag_detail"] or value["piece_open"])
    return Check("C13", "pass")


def row_c14(ctx: Landing) -> Check:
    if not ctx.addendum:
        return Check("C14", "unknown", detail="The addendum could not be read")
    value = ctx.addendum
    done = ctx.done | set(value["pieces_done"])
    if ((value["pieces_done"] and (value["confidence"] == "low" or value["done_when_unsure"]))
            or value["step_up"] in done):
        return Check("C14", "flag", detail="Unsure finished work goes to the audit, not a redo")
    return Check("C14", "pass")


def row_c15(ctx: Landing) -> Check:
    if not ctx.addendum:
        return Check("C15", "unknown", detail="The addendum could not be read")
    return (Check("C15", "flag", detail="; ".join(ctx.addendum["departures"]))
            if ctx.addendum["departures"] else Check("C15", "pass"))


# @beacon[
#   id=oc-relay@row_c14a,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Holds claimed pieces with undone dependants for planned checks, repair checks or high-risk doubt signals.,
# ]
def row_c14a(ctx: Landing) -> Check:
    """Name every finished piece that needs a check before its consumers start."""
    value = ctx.addendum
    if not value:
        return Check("C14a", "unknown", detail="The addendum could not be read")
    pieces = ctx.plan["pieces"]
    git_paths = set((ctx.git.value or {}).get("files", []))
    c10_paths = [entry["path"] for check in ctx.reached if check["id"] == "C10" and check["status"] == "flag"
                 for entry in check["data"] if entry.get("findings")]
    unsure = {entry_id(entry) for entry in value["done_when_unsure"]}
    held = []
    for piece in pieces:
        pid = piece["id"]
        if pid not in value["pieces_done"] or not any(
            p["id"] != pid and p["id"] not in ctx.done and depends_on(p["id"], {pid}, pieces) for p in pieces
        ):
            continue
        if piece.get("check") == "after" or pid in ctx.reopened:
            held.append({"piece": pid, "detail": f"{pid} · planned"})
            continue
        if piece["risk"] != "high":
            continue
        signals = ["confidence: low"] if value["confidence"] == "low" else []
        item_ids = {item["id"] for item in piece["done_when"]}
        signals += [f"done_when_unsure: {iid}" for iid in sorted(unsure & item_ids)]
        for entry in value["departures"]:
            token = entry_id(entry).strip("`'\"")
            path = (token in git_paths or "/" in token or "\\" in token
                    or re.search(r"\.[A-Za-z][\w-]*(?::\d+)?$", token))
            if token == pid or token in item_ids or re.fullmatch(r"S\d+", token) or path:
                signals.append("departures: " + " ".join(entry.splitlines()))
        tests = [entry.partition("::")[0] for entry in piece["tests"]]
        signals += [f"C10: {path}" for path in c10_paths
                    if any(path == test or fnmatch.fnmatchcase(path, test) for test in tests)]
        if signals:
            held.append({"piece": pid, "detail": f"{pid} · doubt: " + "; ".join(signals)})
    if held:
        return Check("C14a", "stop", "check_due", "\n".join(item["detail"] for item in held), held)
    return Check("C14a", "pass")


def row_c16(ctx: Landing) -> Check:
    if not ctx.addendum:
        return Check("C16", "unknown", detail="The addendum could not be read")
    counts = dict(ctx.spills)
    if ctx.addendum["landing"] == "continues":
        pid = open_piece(ctx.addendum["piece_open"], ctx.plan["pieces"])
        counts[pid] = counts.get(pid, 0) + 1
        if counts[pid] >= 2 or len([p for p, n in counts.items() if n]) * 3 > len(ctx.plan["pieces"]):
            return Check("C16", "stop", "spill_limit", "The piece or series spill limit was reached", counts)
    return Check("C16", "pass", data=counts)


def row_c17(ctx: Landing) -> Check:
    if not ctx.addendum:
        return Check("C17", "unknown", detail="The addendum could not be read")
    left = {p["id"] for p in ctx.plan["pieces"]} - ctx.done - set(ctx.addendum["pieces_done"])
    if ctx.legs_used >= ctx.leg_cap and left:
        return Check("C17", "stop", "cap_reached", "Pieces remain at the leg cap")
    return Check("C17", "pass")


# One ordered table. R2 fills these named slots without changing the loop.
CHECK_ROWS = (
    ("W", row_w), ("W2", row_w2), ("L1", row_l1), ("L2", row_l2), ("F", row_f),
    ("C1", row_c1), ("C2", row_c2), ("C3", row_c3), ("C3a", row_c3a), ("C4", row_c4),
    ("C5", row_c5), ("C6", row_c6), ("C7", row_c7), ("C8", row_c8), ("C9", row_c9), ("C10", row_c10),
    ("C11", row_c11), ("C12", row_c12), ("C13", row_c13), ("C14", row_c14), ("C15", row_c15),
    ("C14a", row_c14a), ("C16", row_c16), ("C17", row_c17),
)


def cause_lines(causes) -> str:
    return "\n".join(
        f"{cause['id']} · {cause['reason']} · {detail}"
        for cause in causes
        for detail in ([item["detail"] for item in cause["data"]] if cause["id"] == "C14a"
                       else [" ".join(cause["detail"].splitlines())])
    )


# @beacon[
#   id=oc-relay@landing_check,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Runs L1/L2 and C1–C17 in order: L1 still checks the live leg socket note via read_landing and C1 verifies the live standing prompt sha256, while L2 consumes committed relay_leg_handups without parsing addendum YAML or title words.,
# ]
def landing_check(ctx: Landing) -> dict:
    """Evaluate once, distinguishing a full gate from one that stopped early."""
    checks, flags, held = [], [], []
    step_up, waiting = None, None

    def result(action, reason="", detail="", *, complete=False, causes=None):
        return {"action": action, "reason": reason, "detail": detail, "checks": checks,
                "flags": flags, "step_up": step_up, "complete": complete,
                "causes": held if causes is None else causes}

    for row, evaluate in CHECK_ROWS:
        check = evaluate(ctx)
        record = check.record()
        checks.append(record)
        ctx.reached = list(checks)
        if ctx.on_check is not None:
            ctx.on_check(checks)
        if check.status in ("flag", "unknown"):
            flags.append(record)
        if check.step_up is not None:
            step_up = step_up or check.step_up
        if check.status == "wait" and row == "W":
            waiting = check
            continue  # W2 still observes a running session before another wait.
        if check.status in ("back", "wait"):
            return result(check.status, check.reason, check.detail)
        if check.status == "stop":
            if row in ("W", "W2", "L1"):
                return result("stop", check.reason, check.detail)
            held.append(record)
            if row in ("C2", "C17"):
                return result("stop", check.reason, cause_lines(held), complete=row == "C17")
        if row == "W2" and waiting:
            return result("wait", detail=waiting.detail)
        if check.status == "step_up":
            step_up = step_up or check.data
    if held:
        return result("stop", held[0]["reason"], cause_lines(held), complete=True)
    if step_up:
        return result("step_up", detail=step_up["reason"], complete=True)
    return result("continue", complete=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def series_core(handle: str) -> str:
    import oc_stamp
    value = oc_stamp.ap_handle(handle)
    if not value:
        raise FormError("The series must be an Anchor Point handle")
    return value[4:-1]


# @beacon[
#   id=oc-relay@require_program_hold,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=The shared retired-Conductor fence before a relay mutation (arm, resume, cancel, a leg start): one index-only Room.holds through conductor_fence for the series' program. A programless call and every non-Conductor caller pass at once, and a refusal exits 5 before any series or session write.,
# ]
def require_program_hold(program) -> None:
    """Refuse a retired Conductor before a relay mutation; a programless or non-Conductor call returns at once."""
    if not program:
        return
    from conductor_fence import require_conductor_hold
    require_conductor_hold(program)


def epoch(value):
    """Convert the relay's in-memory UTC display value to a typed timestamp."""
    if value is None or isinstance(value, (int, float)):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def utc_stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


def room_data(answer):
    """Unwrap a Room answer without converting an unavailable authority into empty state."""
    if not answer.get("ok"):
        error = answer.get("error") or {}
        if error.get("code") == "relay_migration_pending":
            raise RelayNotMigrated(error.get("message", "relay migration is pending"))
        if error.get("code") == "not_found":
            raise RelayNotFound(error.get("message", "relay series not found"))
        raise RelayError(error.get("message", str(error)))
    return answer["data"]


ROLE_TEXT = {"step_down_implementer": "step-down implementer",
             "step_up_implementer": "step-up implementer", "implementer": "implementer"}


def encode_first_input_answer(value):
    """Keep a complete native answer in its declared TEXT column, not a whole-series blob."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, (dict, list)) else value


def decode_first_input_answer(value):
    if not isinstance(value, str):
        return value
    try:
        decoded = json.loads(value)
    except ValueError:
        return value
    return decoded if isinstance(decoded, (dict, list)) else value


def handup_addendum(row):
    """Render complete authored hand-up columns and typed references into the landing table's working form."""
    if row is None:
        return None
    value = {"landing": row["landing"], "confidence": row["confidence"], "flag": row["flag"],
             "pieces_done": row["pieces_done"], "piece_open": row.get("piece_open") or "",
             "next_step": row.get("next_step") or "", "new_facts": [], "dead_ends": [], "stale": [],
             "departures": [], "done_when_unsure": [], "doubts": row["doubts"],
             "step_up": row["step_up"] or "none", "flag_detail": row["flag_detail"],
             "submission_attempt": row["attempt"]}
    fields = {"stale_line": "stale", "departure": "departures", "new_fact": "new_facts",
              "dead_end": "dead_ends", "done_when_unsure": "done_when_unsure"}
    for ref in row.get("refs") or []:
        identifier = ref.get("line_id") or ref.get("piece_id")
        text = f"{identifier}: {ref['detail']}" if identifier else ref["detail"]
        value[fields[ref["ref_kind"]]].append(text)
    return value


def evaluation_view(row):
    """Typed evaluation progress plus verified immutable evidence, never a live note scraper."""
    result = None
    if row["result_action"] is not None:
        result = {"action": row["result_action"], "reason": row["result_reason"] or "",
                  "detail": row["result_detail"] or "", "complete": bool(row["result_complete"]),
                  "checks": row["checks"], "causes": row["result_causes"], "flags": row["result_flags"],
                  "step_up": next((c.get("step_up") or c.get("data") for c in row["checks"]
                                  if c.get("step_up") or c.get("id") == "C12"
                                  and c.get("status") in ("step_up", "pending")), None)}
    git = {"status": row["git_status"] or "n/a", "detail": row["git_detail"] or "",
           "value": row.get("git_summary")}
    if git["value"] is not None:
        git["value"] = {**git["value"], "integrity": row.get("git_integrity")}
    facts = {"leg": row["leg_num"], "evaluation": row["evaluation_num"],
             "git": git, "ledger": {"status": row["ledger_status"] or "n/a",
                                  "detail": row["ledger_detail"] or ""},
             "receipts": {"status": row["receipts_status"] or "n/a",
                          "detail": row["receipts_detail"] or ""},
             "sessions": row.get("facts_sessions"),
             "totals": {"calls": row["facts_calls"], "tokens": row.get("facts_tokens")},
             "tests": row.get("facts_tests"), "last_errors": row.get("facts_last_errors"),
             "claims": row.get("facts_claims") or [], "checks": row["checks"],
             "done_when_items": row.get("facts_done_when_items"),
             "refreshed_at": row["facts_refreshed_at"]}
    view = {"number": row["evaluation_num"], "written": bool(row["summary_written"]),
            "credited": bool(row["credited"]), "abandoned": bool(row["abandoned"]),
            "status": row["status"], "checks": row["checks"], "git": git,
            "addendum": row.get("addendum"), "raw_addendum": row["raw_addendum"] or ""}
    if result is not None:
        view["result"] = result
    if row["running_command"]:
        view["running_command"] = row["running_command"]
    locator = {"file": row["evidence_file"], "json_path": row.get("evidence_json_path") or ["facts"],
               "bytes": row["evidence_bytes"], "sha256": row["evidence_sha256"]}
    if row["ledger_path"] and row["ledger_sha256"]:
        view["_body_artifact"] = {"file": row["ledger_path"], "sha256": row["ledger_sha256"]}
    if row["evidence_file"]:
        view["_artifact"] = locator
    view["facts"] = facts
    view["gathered"] = facts
    if row["evidence_handle"]:
        view["evidence"] = {"handle": row["evidence_handle"], "key": row["pub_key"]}
        if row["evidence_file"]:
            view["evidence"].update(locator)
    return view


def load_evaluation_detail(view):
    """Load raw immutable evidence only for the current publication or a requested evidence projection."""
    body_artifact = view.get("_body_artifact")
    locator = body_artifact or view.get("_artifact") or view.get("evidence") or {}
    if not locator.get("file") or view.get("_detail_loaded"):
        return view
    try:
        raw = Path(locator["file"]).read_bytes()
        payload = json.loads(raw)
        if body_artifact:
            require(hashlib.sha256(raw).hexdigest() == locator["sha256"],
                    f"Evaluation body hash mismatch: {locator['file']}")
            facts = payload["facts"]
        else:
            selected, problem = file_records.read_locator(locator)
            require(problem is None, problem or "Evaluation evidence is unavailable")
            facts = json.loads(selected)
        view["facts"], view["gathered"] = facts, facts
        view["git"] = facts.get("git", view.get("git"))
        if payload.get("relay_record"):
            view["file_payload"] = payload
        if payload.get("ledger") is not None:
            view["ledger"] = payload["ledger"]
        view["_detail_loaded"] = True
    except (OSError, ValueError, KeyError) as error:
        # Released evidence does not erase the terminal typed record. An unfinished
        # publication still cannot fabricate a raw body from compact summaries.
        view["evidence_error"] = f"Evaluation evidence unavailable: {locator['file']}: {error}"
    return view


# @beacon[
#   id=oc-relay@project_series,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Projects Room rows into active plans and retained history, reading authored hand-up fields from their own columns and restoring native answers and P0 baseline availability; no live prose or old evaluation overrides a submission.,
# ]
def project_series(snapshot, series):
    """Project normalized Room rows, with current authored hand-ups authoritative over old evaluation snapshots."""
    rows = lambda key: [row for row in snapshot[key] if row["series_ap"] == series]
    root = next(row for row in snapshot["series_rows"] if row["series_ap"] == series)
    pieces = [row for row in rows("pieces") if row["state"] != "retired"]
    standing = {row["line_id"]: {"text": row["text"], "binding": bool(row["binding"])}
                for row in rows("standing_lines") if row["active"]}
    options = {"worktree": root["worktree_path"], "scratch": root["scratch_path"],
               "legs": root["leg_cap"], "stall_minutes": root["stall_minutes"],
               "unknown_minutes": root["unknown_minutes"], "lump": root["lump_mode"],
               "lump_with": root["lump_with_ap"], "overlap": bool(root["overlap_enabled"]),
               "round": bool(root["round_mode"]), "then": root["then_instruction"],
               "audit": root["audit_dock_ap"], "audit_deferred": bool(root["audit_deferred_flag"])}
    outcome = ({"code": root["outcome_code"], "reason": root["outcome_reason"],
                "detail": root["outcome_detail"] or "",
                **({"landing_stop": root["outcome_landing_stop"]} if root["outcome_landing_stop"] else {})}
               if root["outcome_reason"] is not None else None)
    state = {"series": series, "revision": root["version"], "state": root["state"],
             "program": root["program_ap"], "unit": root["unit_ap"], "n": root["series_num"],
             "standing_prompt": {"ap": root["standing_prompt_ap"], "sha256": root["standing_prompt_sha256"]},
             "standing_lines": standing, "clause": root["clause_ap"], "first_header": root.get("first_header"),
             "options": options, "record_format": root["record_format"], "ruling": root["ruling_ap"],
             "base": root["base_sha"], "head": root["head_sha"], "credited_head": root["credited_head_sha"],
             "created": utc_stamp(root["started_at"]), "ended": utc_stamp(root["finished_at"]),
             "owner_pid": root["owner_pid"], "owner_start": root["owner_start"],
             "owner_boot_id": root["owner_boot_id"], "ownerPid": root["owner_pid"], "ownerStart": root["owner_start"],
             "owner_alive": RelayStore.owner_is_alive(root), "outcome": outcome, "report": root["report_ap"],
             "report_error": root["report_error"], "cancel_requested": bool(root["cancel_requested"]),
             "clean": bool(root["clean"]), "series_result": root["series_result"],
             "cast": {**{key: root["cast_" + key] for key in ("step_down", "step_up", "piece_check")},
                      **{key: root["cast_" + key] for key in ("implementer", "finder", "adjudicator")}},
             "plan": {"pieces": [{"id": p["piece_id"], "risk": p["risk"], "route": p["route"],
                                 "after": p["depends_on"], "touches": p["touches"], "tests": p["tests"],
                                 "check": p["check_policy"], "state": p["state"],
                                 "size": {"calls": p["size_calls"], "land_by": p["size_land_by"]},
                                 "done_when": p["done_when"]} for p in pieces],
                      "series": {"allowed_paths": root["plan_allowed_paths"],
                                 "acceptance_files": root["plan_acceptance_files"],
                                 "tests": {"paths": root["plan_test_paths"], "run": root["plan_test_run"]},
                                 "push": root["plan_push"]}},
             "done": [p["piece_id"] for p in pieces if p["state"] == "done"],
             "spills": {p["piece_id"]: p["spills"] for p in pieces if p["spills"]},
             "pending": {p["piece_id"]: p["step_up_reason"] for p in pieces if p["step_up_pending"]},
             "reopened": {p["piece_id"]: {"piece": p["piece_id"], "ruling": p["reopened_ruling_ap"],
                                         "check": p["reopened_check_ap"]}
                          for p in pieces if p["reopened_check_ap"] is not None},
             "initial_git": {"status": root["initial_git_status"] or "unknown",
                             "detail": root["initial_git_detail"] or ""},
             "series_git": {"diff_stat": root["series_git_diff_stat"], "files": root.get("series_git_files")},
             "acceptance_baselines": ({"status": root["acceptance_baseline_status"],
                                      "detail": root["acceptance_baseline_detail"] or "",
                                      "value": root.get("acceptance_baseline") or {}}
                                     if root["acceptance_baseline_status"] else None),
             "records": {"evidence_home": root["evidence_home_ap"]},
             "prescreen": root["prescreen_ap"], "prescreen_run": root.get("prescreen_summary"),
             "prescreen_pending_run": ({"run_id": root["prescreen_pending_run_id"],
                                       "at": utc_stamp(root["prescreen_pending_at"])}
                                      if root["prescreen_pending_run_id"] else None),
             "closing": ({"code": root["closing_code"], "reason": root["closing_reason"],
                          "detail": root["closing_detail"] or ""} if root["closing_reason"] else None),
             "audit": {"verdict": root["audit_status"], "confidence": root["audit_confidence"],
                       "socket": root["audit_verdict_socket_ap"], "work_order_items": root["audit_work_order_count"]},
             "audit_sockets": {role: root[f"audit_{role}_socket_ap"] for role in ("finder", "adjudicator")
                               if root[f"audit_{role}_socket_ap"]},
             "audit_progress": {"complete": bool(root["audit_complete"]),
                                "slots_filled": bool(root["audit_slots_filled"])},
             "legs": [], "piece_checks": [], "flags": [], "stops": [], "reopen_orders": [],
             "ordered_hand_ups": [], "acceptance_recordings": [], "addenda": [],
             "unstarted_legs": [], "unstarted_step_ups": [], "lumped_records": [],
             "test_runs": rows("test_runs"), "_piece_rows": pieces}
    if root["acceptance_baseline_status"] is None and root.get("acceptance_baseline") is not None:
        recordings = rows("acceptance_recordings")
        latest_recording = recordings[-1] if recordings else {}
        baseline_evaluation = next((item for item in rows("evaluations")
                                    if item["leg_num"] == latest_recording.get("after_leg_num")
                                    and item["evaluation_num"] == latest_recording.get("after_evaluation_num")), {})
        state["acceptance_baselines"] = {
            "status": baseline_evaluation.get("git_status") or "unknown",
            "detail": baseline_evaluation.get("git_detail") or "",
            "value": root["acceptance_baseline"]}
    if state["prescreen_run"] is not None:
        state["prescreen_run"] = {
            **state["prescreen_run"], "handle": root["prescreen_ap"],
            "base": root["prescreen_base_sha"], "head": root["prescreen_head_sha"]}
        if root["prescreen_open_handle"] is not None:
            state["prescreen_run"]["open_handle"] = root["prescreen_open_handle"]
    if root["audit_partial_role"]:
        state["audit_progress"]["partial"] = root["audit_partial_role"]
    slots = {role: {"handle": root[f"audit_{role}_socket_ap"], "after": root[f"audit_{role}_slot_after"],
                    "done": bool(root[f"audit_{role}_slot_done"])}
             for role in ("finder", "adjudicator") if root[f"audit_{role}_slot_after"] is not None}
    if slots:
        state["audit_progress"]["slots"] = slots
    if root["audit_covered_by_series_ap"]:
        state["audit"]["covered_by"] = {"series": root["audit_covered_by_series_ap"],
                                       "report": root["audit_covered_by_report_ap"]}
    if root["audit_deferred_report_ap"]:
        state["deferred_audit"] = {"report": root["audit_deferred_report_ap"],
                                    "superseded_by": root["audit_superseded_by_ap"]}
    if root["step_up_unavailable_detail"] is not None:
        state["step_up_unavailable"] = {"detail": root["step_up_unavailable_detail"],
                                         "agents": root.get("step_up_unavailable_agents") or []}
    if root["piece_check_armed"]:
        state["piece_check"] = {**(root.get("piece_check_config") or {}), "ruling": root["piece_check_ruling_ap"]}
    else:
        state["piece_check"] = None
    if root["interim_outcome_reason"]:
        state["interim_return"] = {"outcome": {"code": 0, "reason": root["interim_outcome_reason"],
                                               "detail": "The clean series audit is running"},
                                    "report": root["interim_report_ap"], "consumed": bool(root["interim_consumed"])}
    for row in rows("acceptance_recordings"):
        before, after = row["before"], row["after"]
        digest = lambda item: item.get("sha256") if isinstance(item, dict) else item
        state["acceptance_recordings"].append({
            "kind": row["kind"], "head": row["head_sha"], "ruling": row["ruling_ap"],
            "after_landing": [row["after_leg_num"], row["after_evaluation_num"]] if row["after_leg_num"] else None,
            "paths": [{"path": path, "old_sha256": digest(before.get(path)), "new_sha256": digest(after.get(path))}
                      for path in row["paths"]]})
    for row in rows("series_orders"):
        if row["order_kind"] == "flag":
            state["flags"].append({"id": row["flag_id"], "leg": row["leg_num"], "status": row["status"],
                                   "reason": row["reason"] or "", "detail": row["detail"],
                                   "data": row.get("data"), "step_up": row.get("step_up")})
        elif row["order_kind"] == "stop":
            state["stops"].append({"code": row["code"], "reason": row["reason"], "detail": row["detail"],
                                   "landing_stop": row["landing_stop"], "at": utc_stamp(row["recorded_at"])})
        elif row["order_kind"] == "reopen":
            state["reopen_orders"].append({"piece": row["piece_id"], "ruling": row["ruling_ap"],
                                           "check": row["check_ap"]})
        else:
            state["ordered_hand_ups"].append({"piece": row["piece_id"], "ruling": row["ruling_ap"],
                                             "reason": row["reason"]})
    for row in rows("legs"):
        attempts = [{"agent": a["agent"], "session": a["session_id"], "status": a["status"],
                     "start": utc_stamp(a["started_at"]), "end": utc_stamp(a["ended_at"]),
                     "exit_code": a["exit_code"], "detail": a["detail"]}
                    for a in rows("leg_attempts") if a["leg_num"] == row["leg_num"]]
        evaluations = [evaluation_view(e) for e in rows("evaluations") if e["leg_num"] == row["leg_num"]]
        h = row.get("header") or {**(root.get("first_header") or {}), "role": ROLE_TEXT[row["role"]],
                                   "pieces": row["assigned_pieces"], "leg": row["leg_num"]}
        handups = [item for item in rows("handups") if item["leg_num"] == row["leg_num"]]
        latest = handups[-1] if handups else None
        value = handup_addendum(latest)
        requests = [item for item in rows("series_orders")
                    if item["order_kind"] == "hand_up" and item["leg_num"] == row["leg_num"]]
        if value and requests:
            value["step_up"] = requests[-1]["piece_id"]
            value["doubts"] = requests[-1]["reason"] or ""
        leg = {"leg": row["leg_num"], "socket": row["socket_ap"], "header": h, "session": row["session_id"],
               "own_sessions": row["own_sessions"], "phase": row["status"], "agent": row["agent"] or None,
               "start": utc_stamp(row["started_at"]) if attempts or row["status"] != "prepared" else None,
               "end": utc_stamp(row["ended_at"]), "checks": row["checks"], "attempts": attempts,
               "agent_list": row["agent_list"], "agent_index": row["agent_index"], "start_error": row["start_error"],
               "unknown_since": row["unknown_since"], "back_counts": row["back_counts"],
               "observation_flags": row["observation_flags"], "switches": row["switches"],
               "handup": value, "handup_attempt": latest["attempt"] if latest else None,
               "evaluations": [e for e in evaluations if e["status"] != "pending"]}
        if row["status"] in ("prepared", "starting") and attempts and (
                attempts[-1]["session"] is None or attempts[-1]["status"] in ("provider_error", "failed")):
            leg["session"] = None
        if row["credited"] is not None:
            leg["credited"] = bool(row["credited"])
        for column, key in (("landing_override", "landing"), ("landing_stop", "landing_stop"),
                            ("raw_addendum", "raw_addendum"), ("resumed_after", "resumed_after")):
            if row.get(column) is not None:
                leg[key] = row[column]
        if row["last_wait_code"] is not None:
            leg["last_wait"] = {"code": row["last_wait_code"], "text": row["last_wait_text"] or ""}
        if row["stall_status"] is not None:
            leg["stall"] = {"status": row["stall_status"], "detail": row["stall_detail"] or "",
                            "value": row.get("stall_value")}
        if row["back_check"] is not None:
            leg["back"] = {key: row.get("back_" + key) for key in ("check", "reason", "message", "phase", "scope")}
        if row["first_input_session"]:
            leg["first_input"] = {"session": row["first_input_session"],
                                   "answer": decode_first_input_answer(row["first_input_answer"]),
                                   "witness": row.get("first_input_witness"), "retained": bool(row["first_input_retained"]),
                                   "at": utc_stamp(row["first_input_at"])}
        if row["destructive_ruling_ap"]:
            leg["destructive_ruling"] = {"ruling": row["destructive_ruling_ap"],
                                          "findings": row["destructive_ruling_findings"]}
        if evaluations:
            last = evaluations[-1]
            if last["status"] == "pending":
                leg["evaluation_pending"] = last
            completed = [e for e in evaluations if e.get("result") and e["status"] != "pending"]
            if completed:
                previous = completed[-1]
                leg["evaluation"] = previous["result"]
                leg["git"] = previous["git"].get("value")
                leg["facts"] = previous["facts"]
                # An evaluation snapshots its submitted facts. Later unprocessed submissions
                # belong to handup, not to the previously credited addendum.
                if previous.get("addendum") is not None:
                    leg["addendum"] = previous["addendum"]
        if row["git_acceptance"] is not None:
            leg.setdefault("git", {})["acceptance"] = row["git_acceptance"]
        leg["has_series_result"] = bool(row["has_series_result"])
        if value and "addendum" not in leg and row["raw_addendum"]:
            leg["addendum"] = value
        if leg.get("raw_addendum"):
            state["addenda"].append({"leg": row["leg_num"], "text": leg["raw_addendum"]})
        state["legs"].append(leg)
    for row in rows("unstarted_legs"):
        state["unstarted_step_ups" if row["disposition"] == "step_up_deferred" else "unstarted_legs"].append({
            "leg": row["leg_num"], "socket": row["socket_ap"], "header": row.get("header"),
            "agent_list": row["agent_list"], "attempts": row["attempts"], "start_error": row["start_error"]})
    for row in rows("piece_checks"):
        record = {"id": row["check_id"], "piece": row["piece_id"], "number": row["check_num"],
                  "leg": row["leg_num"], "evaluation": row["evaluation_num"], "kind": row["kind"],
                  "reason": row["reason"], "phase": row["phase"], "socket": row["socket_ap"],
                  "session": row["session_id"], "agent": row["agent"], "agent_index": row["agent_index"],
                  "attempts": row["attempts"], "restarted": bool(row["restarted"]),
                  "followup_sent": bool(row["followup_sent"]), "unknown_since": row["unknown_since"],
                  "application": row["application_ap"], "action": row["action"], "problem": row["problem"],
                  "not_applied": row["not_applied_reason"], "findings": row["findings_text"] or row["note"],
                  "line": row["verdict_line"], "verdict": ({"piece": row["piece_id"], "verdict": row["verdict"],
                                                            "reason": row["verdict_reason"] or row["note"] or ""}
                                                           if row["verdict"] else None),
                  "pins": {"from": row["pin_from_sha"], "to": row["pin_to_sha"],
                           "prompt_sha256": row["pin_prompt_sha256"]}}
        if row["landed_session_id"]:
            record["landed"] = {"session": row["landed_session_id"], "at": utc_stamp(row["landed_at"])}
        if row["last_wait_code"] is not None:
            record["last_wait"] = {"code": row["last_wait_code"], "text": row["last_wait_text"]}
        if row.get("observation_value") is not None:
            record["observation"] = {"value": row["observation_value"], "published": bool(row["observation_published"]),
                                     "error": row["observation_error"]}
        state["piece_checks"].append(record)
    phases = rows("piece_check_phases")
    state["piece_check_phase"] = None
    if phases:
        row = phases[0]
        phase = {"active": bool(row["active"]), "leg": row["leg_num"], "evaluation": row["evaluation_num"],
                 "queue": row["queue"], "reasons": row["reasons"], "current": row["current_check_id"],
                 "resolved": row["resolved"], "cause_detail": row["cause_detail"],
                 "transitioned": bool(row["transitioned"]), "note": row["note"], "version": row["version"]}
        if row["stop_reason"]:
            phase["stop"] = {"reason": row["stop_reason"], "problem": row["stop_detail"] or "",
                             "landing_stop": row["stop_landing_stop"], "note": row["stop_note"] or ""}
        state["piece_check_phase"] = phase
    for row in rows("audits"):
        run = {"id": row["audit_id"], "phase": row["slot_phase"], "session": row["session_id"],
               "agent": row["agent"], "unknown_since": row["unknown_since"], "detail": row["detail"],
               "start": utc_stamp(row["started_at"]), "end": utc_stamp(row["finished_at"]),
               "finder_state": row["finder_state"], "verdict": row["verdict"], "confidence": row["confidence"],
               "verdict_ap": row["verdict_ap"],
               "work_order_items": [i for i in rows("work_order_items") if i["audit_id"] == row["audit_id"]]}
        if row["last_wait_code"] is not None:
            run["last_wait"] = {"code": row["last_wait_code"], "text": row["last_wait_text"]}
        if row["first_input_session"]:
            run["first_input"] = {"session": row["first_input_session"],
                                   "answer": decode_first_input_answer(row["first_input_answer"]),
                                   "witness": row.get("first_input_witness"), "retained": bool(row["first_input_retained"]),
                                   "at": utc_stamp(row["first_input_at"])}
        state["audit_progress"][row["role"]] = run
    return state


def read_series(series, *, store=None):
    """Read the single Room graph on a reader connection, including normalized lumped predecessors."""
    if store is not None and store.path is None:
        # Store.memory is the same read-only Room seam without a second file connection.
        snapshot = room_data(Room.over(store).relay_snapshot(series, include_lumped=True))
        path = None
    else:
        with Store.reader(store.path if store is not None else None) as reader:
            snapshot = room_data(Room.over(reader).relay_snapshot(series, include_lumped=True))
            path = str(reader.path)
    state = project_series(snapshot, series)
    state["lumped_records"] = [project_series(snapshot, ap) for ap in snapshot["series_aps"] if ap != series]
    state["_store_path"] = path
    return state


# @beacon[
#   id=oc-relay@RelayRun,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Application lifetime for one relay: opens writable Store.open() by default, reads Room snapshots over self.store via read_series, and runs transitions through RelayStore; no legacy JSON file or lock remains.,
# ]
class RelayRun:
    """Own a connection, not a persistence dialect; callers invoke named RelayStore domain transitions."""
    def __init__(self, series, *, store=None):
        self.series = f"[ap:{series_core(series)}]"
        self._owned = store is None
        self.store = store if store is not None else Store.open()
        self.writer = RelayStore(self.store)
        self.writer.require_migrated(self.store)

    def read(self):
        return read_series(self.series, store=self.store)

    def close(self):
        if self._owned:
            self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def owner_alive(state: dict) -> bool:
    return RelayStore.owner_is_alive(state)


# @beacon[
#   id=oc-relay@spawn_owner,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Spawns detached relay --owner through snapshot-relative oc.sh and journals the child process witness under series CAS without reinstalling ownership after a fast finish; still lazily imports removed proc_witness.proc_witness.,
# ]
def spawn_owner(store: RelayRun) -> tuple[int, str | None, str | None]:
    """Detach without caller pipes, retaining the full child witness before the caller returns."""
    command = ["bash", str(Path(__file__).with_name("oc.sh")), "relay", "--owner", store.series]
    process = subprocess.Popen(command, cwd=str(Path(__file__).resolve().parent.parent),
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               close_fds=True, start_new_session=True)
    from proc_witness import proc_witness
    witness = proc_witness(process.pid)
    if witness and witness.get("boot_id") is not None:
        state = store.read()
        if not state.get("outcome"):
            try:
                store.writer.claim_owner(
                    store.series, owner_pid=process.pid, owner_start=str(witness["start_ticks"]),
                    owner_boot_id=witness["boot_id"], expected_version=state["revision"])
            except RelayConflict:
                # The child already claimed or finished, or a concurrent request
                # changed the root. Its own owner() still claims its exact witness.
                pass
        return process.pid, str(witness["start_ticks"]), witness["boot_id"]
    return process.pid, None, None


def plain_code(code):
    """Keep the integer of an oc_doorbell.Outcome, not its attached display headline."""
    return int(code) if isinstance(code, int) else code


class Runtime:
    """Thin adapters only: seat starts and waits stay in their existing owners."""
    async def _read(self, handle):
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            name, note = await wf.read_note(handle)
        if name.startswith("[name: not editable] "):
            # read_note consumes the banner line but not its blank separator.
            # The rest is the same decoded text as node.read's exact export.
            return name, note.removeprefix("\n")
        # A system advisory can precede the banner. Report it separately.
        if banner := re.search(r"(?m)^(\[name: not editable\] .*)\n\n", note):
            print((name + "\n" + note[:banner.start()]).rstrip("\n"), file=sys.stderr)
            return banner[1], note[banner.end():]
        return name, note

    def read(self, handle) -> tuple[str, str]:
        return asyncio.run(self._read(handle))

    async def _children(self, handle):
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            return await wf.children(handle)  # accepts an Anchor Dock

    def children(self, handle) -> list[dict]:
        return asyncio.run(self._children(handle))

    async def _capture(self, parent, name, note, *, record_kind="note"):
        from oc_common import WorkflowyHTTP
        from oc_seal import capture
        async with WorkflowyHTTP() as wf:
            handle, error = await capture(wf, parent, name, note, record_kind=record_kind)
        if error:
            raise RuntimeError(error)
        return handle

    def capture(self, parent, name, note, *, record_kind="note") -> str:
        return asyncio.run(self._capture(parent, name, note, record_kind=record_kind))

    async def _append(self, handle, text, separator):
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            reply = await wf.call("node", "append_note", {"node_handle": handle, "text": text, "separator": separator})
        value = json.loads(reply) if isinstance(reply, str) else reply
        if not isinstance(value, dict) or not value.get("success"):
            raise RuntimeError(f"Append was not acknowledged: {reply}")

    def append(self, handle, text, separator="\n\n"):
        return asyncio.run(self._append(handle, text, separator))

    async def _replace_slots(self, handle, replacements):
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            reply = await wf.call("node", "edit", {"node_handle": handle, "diff": "none",
                "note_edits": [{"search": token, "replace": value, "replace_all": True}
                               for token, value in replacements.items()]})
        value = json.loads(reply) if isinstance(reply, str) else reply
        if not isinstance(value, dict) or not value.get("success"):
            raise RuntimeError(f"Audit slot replacement was not acknowledged: {reply}")
        edits = value.get("edit_results")
        if not isinstance(edits, list) or len(edits) != len(replacements):
            raise RuntimeError("The audit slot replacement's match ledger is unavailable")
        return all(entry.get("matched") for entry in edits)

    def replace_slots(self, handle, replacements):
        return asyncio.run(self._replace_slots(handle, replacements))

    async def _create_dock(self, parent, topic, description):
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            reply = await wf.call("anchor", "dock.create",
                                  {"parent_handle": parent, "topic": topic, "description": description,
                                   "local": True, "ap_id": "auto", "record_kind": "note"})
        value = json.loads(reply) if isinstance(reply, str) else reply
        if not isinstance(value, dict) or value.get("success") is False or value.get("error"):
            raise RuntimeError(f"Evidence Dock creation was not acknowledged: {str(reply)[:300]}")
        detail = value.get("detail") or {}
        handle = detail.get("uuid") or (detail.get("root_node_ids") or [None])[0]
        if not handle:
            raise RuntimeError(f"Evidence Dock creation returned no handle: {str(reply)[:300]}")
        return handle

    def create_dock(self, parent, topic, description) -> str:
        """The one thin Dock adapter: the canonical anchor.dock.create surface, local."""
        return asyncio.run(self._create_dock(parent, topic, description))

    def sealed_program(self, program) -> tuple[str, str]:
        """Use the existing seal-status owner, including reopened and archived programs."""
        import oc_seal_status
        async def read():
            _, note = await self._read(program)
            return await oc_seal_status.sealed_now(series_core(program), note, self._read)
        return asyncio.run(read())

    def validate_agent(self, agent: str) -> None:
        import oc_backend
        import oc_quick
        import oc_seat
        # No relay-owned agent roster. These are the existing admission paths.
        if oc_seat.seat_backend(agent, None) == "claude":
            try:
                oc_seat.validate_claude_quick(agent)
            except oc_backend.SeatError as exc:
                if exc.exit_code not in (6, 7):
                    raise
                # Model/prompt identity was already checked. The actual start
                # still runs the same quota/cap guard and reports start_refused.
                print(f"Admission at start: {exc}")
        else:
            oc_quick.check_runtimes(agent, oc_seat.agent_model(agent), oc_seat.agent_variant(agent) or "")

    def start_leg(self, agent, socket, program, role) -> str:
        import oc_seat
        import oc_seat_posture as posture
        from allocator_providers import deepseek_pools
        require_program_hold(program)   # a retired Conductor starts no leg
        row = START_ROWS.get(role, "IMPL.primary")
        if role == "step-down implementer" and program and not posture.disabled():
            family = posture.family_of(posture.model_of_agent(agent), posture.call_families())
            if family in deepseek_pools():
                closure = posture.closed_families(program)
                agent, _, _ = oc_seat.worker_seat(agent, program=program, closure=closure, row=row)
        return oc_seat.start_quick(agent=agent, socket=socket, program=program, launcher="oc_relay", row=row)

    # @beacon[
    #   id=oc-relay@Runtime.find_session,
    #   slice_labels=opc-relay-series,opc-room-api,
    #   kind=ast,
    #   comment=Find a socket's newest canonical session across Claude, OpenCode and Neon by paging Room.socket; return known(None) only with complete coverage and Evidence("unknown") on silent coverage or lookup failure.,
    # ]
    def find_session(self, socket) -> Evidence:
        import oc_meta
        import oc_stamp
        from engine.meta.views import any_silent, unread as coverage_unread
        try:
            target = oc_stamp.ap_handle(socket)
            if not target:
                return Evidence("unknown", detail=f"Session lookup failed: invalid socket {socket!r}")
            with oc_meta.open_room() as room:
                rows, pages = oc_meta._room_pages(lambda cursor: room.socket(target, cursor=cursor))
                if all((p.get("error") or {}).get("code") == "not_found" for p in pages):
                    return known(None)
                err = next((p.get("error") for p in pages if p.get("error")), None)
                if err or any((p.get("coverage") or {}).get("store", "ok") != "ok" for p in pages):
                    msg = (err or {}).get("message") or "Room socket lookup unavailable"
                    return Evidence("unknown", detail=f"Session lookup failed: {msg}")
                cov = oc_meta._room_typed_coverage(room, pages, listing=True)
                if any_silent(cov) or (not rows and coverage_unread(cov)):
                    return Evidence("unknown", detail=f"Session lookup incomplete: unread {', '.join(coverage_unread(cov)) or 'silent'}")
            if not rows:
                return known(None)
            newest = max(rows, key=lambda r: (r.get("created") or 0, str(r.get("id") or "")))
            return known(newest.get("id"))
        except Exception as exc:
            return Evidence("unknown", detail=f"Session lookup failed: {exc}")

    def finish_first_input(self, sid) -> dict:
        """The first-input owner's entry, its output captured and dropped, its exceptions passed through."""
        import oc_seat
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            return oc_seat.finish_first_input(sid)

    # @beacon[
    #   id=oc-relay@Runtime.first_input_witness,
    #   slice_labels=opc-relay-series,opc-room-api,
    #   kind=ast,
    #   comment=Read-only first-input admission witness across Claude, OpenCode and Neon: preserves existing Claude/OpenCode checks and for Neon checks every recorded candidate input UUID against exact accepted durable native receipts until a valid witness or exhaustion; phase or occupancy alone never proves input acceptance.,
    # ]
    def first_input_witness(self, sid) -> dict:
        """Read-only: does this session already hold an accepted input? → {"present", "id", "read"}. It never
        sends and never raises; a failed read is `present: False`. OpenCode: accepted-input evidence only — an
        inbox item or a history user message whose top-level id is a msg_ string (an inbox holds only admitted
        prompts; being busy alone is no evidence). Claude: a recorded input (last_input_uuid, or a pending one)
        while the adapter's phase reads running, waiting, recovering or done — an attention, unknown or starting
        phase is not evidence. Antigravity/Neon: stored state candidate input UUIDs verified against an exact
        accepted, durable native receipt for that execution_id and message_uuid."""
        import oc_seat
        try:
            if sid.startswith("agy-"):
                import oc_agy
                conn = oc_agy.connect(wait=False)
                rec = oc_agy.state(conn, sid)
                if not isinstance(rec, dict):
                    return {"present": False, "id": None, "read": "antigravity state: no matched record"}
                candidates: list[str] = []
                seen: set[str] = set()

                def _add_candidate(val) -> None:
                    if isinstance(val, str):
                        text = val.strip()
                        if text and text not in seen:
                            seen.add(text)
                            candidates.append(text)

                _add_candidate(rec.get("last_input_uuid"))
                for item in (rec.get("pending_message_uuids") or ()):
                    _add_candidate(item)
                for item in (rec.get("pending_inputs") or ()):
                    if isinstance(item, dict):
                        _add_candidate(item.get("message_uuid") or item.get("id"))
                    else:
                        _add_candidate(item)
                if not candidates:
                    return {"present": False, "id": None, "read": "antigravity state: no recorded input candidate"}
                last_reason = "no accepted durable receipt"
                for mid in candidates:
                    try:
                        receipt = conn.call("antigravity", operation="receipt", execution_id=sid, message_uuid=mid)
                    except Exception as exc:  # noqa: BLE001 — try remaining recorded candidates
                        last_reason = f"receipt {mid} unreadable: {type(exc).__name__}"
                        continue
                    if (
                        isinstance(receipt, dict)
                        and receipt.get("execution_id") == sid
                        and receipt.get("message_uuid") == mid
                        and receipt.get("accepted") is True
                        and receipt.get("durable") is True
                        and (
                            receipt.get("accepted_at") is not None
                            or receipt.get("status") in ("accepted", "admitted")
                        )
                    ):
                        return {
                            "present": True,
                            "id": mid,
                            "read": f"antigravity receipt: input {mid} accepted and durable",
                        }
                    last_reason = f"receipt {mid} did not prove accepted durable admission"
                return {"present": False, "id": None, "read": f"antigravity receipt: {last_reason}"}
            if sid.startswith("cc-"):
                st = oc_seat.oc_claude.status(sid)
                record = st.get("record") or {}
                held = st.get("last_input_uuid") or record.get("last_input_uuid")
                pending = record.get("pending_message_uuids") or []
                mid = held or (pending[0] if isinstance(pending, list) and pending else None)
                if (held or pending) and st.get("phase") in ("running", "waiting", "recovering", "done"):
                    return {"present": True, "id": mid,
                            "read": f"claude status: phase {st.get('phase')}, input {mid} accepted"}
                return {"present": False, "id": None,
                        "read": f"claude status: phase {st.get('phase')}, no accepted input"}
            import oc_client
            inbox = oc_seat.oc_inbox(sid)
            for item in inbox if isinstance(inbox, list) else []:
                if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].startswith("msg_"):
                    return {"present": True, "id": item["id"], "read": f"opencode inbox holds {item['id']}"}
            messages = oc_seat.oc_messages(sid)
            for message in messages if isinstance(messages, list) else []:
                if (isinstance(message, dict) and isinstance(message.get("id"), str)
                        and message["id"].startswith("msg_") and oc_client.msg_type(message) == "user"):
                    return {"present": True, "id": message["id"],
                            "read": f"opencode history holds {message['id']}"}
            return {"present": False, "id": None, "read": "no accepted input in the session's inbox or history"}
        except Exception as exc:  # noqa: BLE001 — a witness read never raises and never sends
            why = str(exc).splitlines()[0][:160] if str(exc) else "read failed"
            return {"present": False, "id": None, "read": f"{type(exc).__name__}: {why}"}

    def wait_leg(self, sid) -> tuple[int, str]:
        import oc_seat
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                code = plain_code(oc_seat.wait_any(sid, max_s=5, tail=0))
            return code, output.getvalue()
        except SystemExit as exc:
            return (exc.code if isinstance(exc.code, int) else 1), output.getvalue() + str(exc)
        except Exception as exc:
            return 5, output.getvalue() + f"Seat observation failed: {exc}"

    def resume_leg(self, leg, message, on_scope, on_observation, stall_minutes):
        """Call the actual resume owner once; W2 observes its native scoped wait."""
        import oc_seat
        import oc_backend
        args = ResumeNamespace(on_scope, sid=leg["session"], socket=leg["socket"],
            row={"step-up implementer": "IMPL.step_up", "piece checker": "AUDIT_IMPL.piece_check"}.get(
                leg["header"]["role"], "IMPL.primary"),
            timeout=540, force=False, check_only=False, extend=False, no_wait=False,
            window=None, land_by=None, model=None, variant=None, message=message, sender=("oc_relay", "script"))
        done, answer, output = threading.Event(), {}, io.StringIO()
        def run():
            try:
                with contextlib.redirect_stdout(ThreadOutput(output, sys.stdout)), \
                        contextlib.redirect_stderr(ThreadOutput(output, sys.stderr)):
                    answer["code"] = plain_code(oc_seat.cmd_resume(args))
                answer["guard_refused"] = answer["code"] == 3
            except (SystemExit, oc_backend.SeatError) as exc:
                answer.update(code=getattr(exc, "exit_code", 1), guard_refused=True, error=str(exc))
            except Exception as exc:
                answer.update(code=5, guard_refused=False, error=f"Resume observation failed: {exc}")
            finally:
                done.set()
        threading.Thread(target=run, daemon=True).start()
        while not done.wait(5):
            observed = self.stall(leg["session"], stall_minutes)
            on_observation(observed)
            if observed.status == "available" and observed.value["stalled"]:
                return {"code": 3, "stalled": observed.value, "text": output.getvalue(), "guard_refused": False}
        answer["text"] = output.getvalue() + answer.get("error", "")
        return answer

    def wait_back(self, sid, scope) -> tuple[int, str]:
        """Continue only the existing owner's exported scope, never send again."""
        import oc_seat
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                code = plain_code(oc_seat.do_wait(sid, 5, after=scope["after"], tail=0) if scope["backend"] == "opencode"
                                  else oc_seat.oc_claude.wait(scope["sid"], max_s=5, tail=0))
            if code == 0:
                # A persisted pre-send scope is not proof of a new completed turn.
                if scope["backend"] == "opencode":
                    session = oc_seat.oc_get(f"/api/session/{sid}", timeout=20)
                    turns = oc_seat.split_session_turns(session, oc_seat.oc_messages(sid))[0]
                    if len(turns) <= scope["after"]:
                        return 5, "The BACK's scoped turn has not been observed; no resend"
                else:
                    current = oc_seat.oc_claude.status(scope["sid"])
                    if current.get("last_input_uuid") == scope.get("prior_input_uuid"):
                        return 5, "The BACK's acknowledged input has not been observed; no resend"
            return code, output.getvalue()
        except SystemExit as exc:
            return (exc.code if isinstance(exc.code, int) else 1), output.getvalue() + str(exc)
        except Exception as exc:
            return 5, output.getvalue() + f"Scoped BACK observation failed: {exc}"

    def ledger(self, sid: str, started: str, worktree: str, scratch: str, *, roots=None, _attempt=0) -> Evidence:
        """The approved shared build, then only this leg's transitive session rows."""
        from oc_usage_db import EXIT_LOCKED
        from sqlite_errors import is_sqlite_locked
        from usage_db_store import DEFAULT_DB
        from urllib.parse import quote
        path = Path(os.environ.get("OC_USAGE_DB", str(DEFAULT_DB))).expanduser().resolve()
        roots = list(dict.fromkeys(roots or [sid]))
        requested_at = time.time()
        command = ["bash", str(Path(__file__).with_name("oc.sh")), "usage_db", "build", "--since", started]
        try:
            for attempt in range(_attempt, 2):
                result = subprocess.run(command, capture_output=True, text=True)
                error = result.stdout + result.stderr
                collision = result.returncode == EXIT_LOCKED
                if result.returncode == 0 or not collision or attempt:
                    break
            if result.returncode:
                raise OSError(f"Ledger build exited {result.returncode}: {error.strip()}")
            with sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=60) as db:
                db.row_factory = sqlite3.Row
                build = db.execute("SELECT receipt, completed_at FROM builds WHERE started_at>=? "
                                   "ORDER BY id DESC LIMIT 1", (requested_at,)).fetchone()
                if build is None:
                    raise OSError("The completed ledger refresh receipt is unavailable")
                receipt = json.loads(build["receipt"])
                turns = receipt.get("turns") or {}
                warnings = turns.get("warnings") or {}
                if turns.get("failure") or warnings.get("session_failures") or warnings.get("unreadable_sources"):
                    if turns.get("failure_code") == "sqlite_locked":
                        err = sqlite3.OperationalError(f"The ledger refresh recorded a turns failure: {turns}")
                        err.sqlite_errorcode = sqlite3.SQLITE_BUSY
                        raise err
                    raise OSError(f"The ledger refresh recorded a turns failure: {turns}")
                if receipt.get("since", float("inf")) > datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp():
                    raise OSError("The ledger refresh does not cover the leg's first start")
                seed = " UNION ".join("SELECT ?" for _ in roots)
                sessions = [dict(row) for row in db.execute(
                    f"WITH RECURSIVE roots(id) AS ({seed}), family(id) AS (SELECT id FROM roots UNION "
                    "SELECT s.id FROM sessions s JOIN family f ON s.parent_session=f.id) "
                    "SELECT * FROM sessions WHERE id IN family", roots)]
                if not any(row["id"] == sid for row in sessions):
                    raise OSError("The leg's session is missing from the refreshed ledger")
                ids = [row["id"] for row in sessions]
                placeholders = ",".join("?" for _ in ids)
                retained = retained_ledger_rows(db, ids)
                calls, tools = retained["calls"], retained["tools"]
                by_id = {row["id"]: row for row in sessions}
                for tool in tools:
                    tool["backend"] = by_id[tool["session_id"]]["backend"]
                    for key in ("input", "edited_paths"):
                        if tool.get(key):
                            tool[key] = json.loads(tool[key]) if isinstance(tool[key], str) else tool[key]
                owners = self.process_owners(tools, worktree) if any(
                    killed_pids(*((command_input(t)[0], command_input(t)[1] or worktree))) for t in tools) else {}
                return known({"sessions": sessions, "calls": calls, "tools": tools, "worktree": worktree,
                               "scratch": scratch, "backend": by_id[sid]["backend"], "process_owners": owners,
                               "refresh": receipt, "refreshed_at": build["completed_at"],
                               **{k: v for k, v in retained.items() if k not in ("calls", "tools")}})
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
            if _attempt == 0 and locals().get("attempt", 0) == 0 and is_sqlite_locked(exc):
                return self.ledger(sid, started, worktree, scratch, roots=roots, _attempt=1)
            return Evidence("unknown", detail=f"Ledger refresh or read failed: {exc}")

    def process_owners(self, tools, worktree) -> dict:
        import oc_seat
        import urllib.parse
        wanted = {pid for t in tools for pid in killed_pids(command_input(t)[0], command_input(t)[1] or worktree)}
        owners = {}
        try:
            locations = oc_seat.oc_get("/api/debug/location", timeout=10)
            if not isinstance(locations, list):
                return owners
            for location in locations:
                shells = oc_seat.oc_get("/api/shell?" + urllib.parse.urlencode(
                    {"location[directory]": location["directory"]}), timeout=10)
                for shell in shells if isinstance(shells, list) else []:
                    pid = shell.get("pid")
                    if pid not in wanted:
                        continue
                    # Do not use a later PID reuse as evidence about an earlier kill.
                    kill_times = [t.get("started_at") for t in tools if pid in killed_pids(
                        command_input(t)[0], command_input(t)[1] or worktree)]
                    began = (shell.get("time") or {}).get("started")
                    if isinstance(began, (int, float)) and any(
                            isinstance(at, (int, float)) and began / 1000 <= at for at in kill_times):
                        owners[str(pid)] = (shell.get("metadata") or {}).get("sessionID")
        except Exception:
            pass  # The scan records unknown for every ownership fact not obtained.
        return owners

    def run_claim(self, item: dict, git: Evidence, worktree: str, *, own_outputs=False, on_run=None) -> Evidence:
        if git.status != "available" or not git.value.get("head"):
            return Evidence("unknown", detail="The claim's head could not be read")
        current = git_facts(worktree, git.value["head"])
        if current.status != "available":
            return Evidence("unknown", detail=current.detail)
        at_head = current.value["head"] == git.value["head"] and current.value["tree"] == git.value["tree"]
        clean = current.value.get("clean") or own_outputs and current.value.get("tracked_dirty") is False
        if not at_head or not clean:
            dirty = ", ".join(current.value.get("dirty_paths", []))
            return Evidence("unknown", detail="The worktree is not clean at the leg's head; no claim command ran"
                            + (f": {dirty}" if dirty else ""))
        if on_run:
            on_run()
        return run_command(item["run"], worktree)

    @contextlib.contextmanager
    def claim_batch(self, git: Evidence, worktree: str):
        # The first command must see the clean pinned head; only later commands
        # may see untracked outputs made by this batch.
        ran = False

        def started():
            nonlocal ran
            ran = True

        def run(item, evidence):
            return self.run_claim(item, evidence, worktree, own_outputs=ran, on_run=started)

        try:
            yield run
        finally:
            if ran:
                current = git_facts(worktree, git.value["head"])
                if current.status == "available" and current.value["head"] == git.value["head"]:
                    paths = sorted(set(current.value.get("untracked_paths", [])) - set(git.value.get("untracked_paths", [])))
                    if paths:
                        subprocess.run(["git", "--literal-pathspecs", "-C", worktree, "clean", "-fd", "--", *paths],
                                       capture_output=True)

    def prescreen_worktrees(self, worktree: str, paths: dict, facts: Evidence) -> Evidence:
        """Only constructions here; all git observations come from git_facts."""
        if facts.status != "available":
            return Evidence("unknown", detail=facts.detail)
        def git(directory, *args):
            result = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True)
            if result.returncode:
                raise OSError(result.stderr.strip() or f"git {args[0]} exited {result.returncode}")
        data = facts.value
        try:
            git(worktree, "worktree", "add", "--detach", paths["open_worktree"], data["head"])
            git(worktree, "worktree", "add", "--detach", paths["blind_worktree"], data["head"])
            blind = paths["blind_worktree"]
            if data["restore_tests"]:
                git(blind, "restore", f"--source={data['base']}", "--staged", "--worktree", "--",
                    *[f":(literal){path}" for path in data["restore_tests"]])
            if data["remove_tests"]:
                git(blind, "rm", "--ignore-unmatch", "--", *[f":(literal){path}" for path in data["remove_tests"]])
            # The finder can branch and commit immediately, with no restoration
            # edits mixed into its Phase 1 tests. This commit is local only.
            git(blind, "-c", "user.name=Relay pre-screen", "-c", "user.email=relay@example.invalid",
                "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-m", "Blind pre-screen start")
            return known({"blind_start": "Local detached commit with base test bytes"})
        except (OSError, ValueError) as exc:
            return Evidence("unknown", detail=f"Pre-screen worktree construction failed: {exc}")

    def run_prescreen(self, command: str, worktree: str) -> Evidence:
        return run_command(command, worktree)

    def first_turn_error(self, sid: str) -> Evidence:
        """Use native terminal error fields, never the wording of a tool error."""
        import oc_seat
        import oc_client
        try:
            if sid.startswith("cc-"):
                import oc_claude_view
                state = oc_seat.oc_claude.status(sid)
                return claude_first_error(state.get("last_result"), oc_claude_view.messages(sid))
            return opencode_first_error(oc_seat.oc_messages(sid))
        except Exception as exc:
            return Evidence("unknown", detail=f"First-turn provider evidence could not be read: {exc}")
    def stall(self, sid, minutes) -> Evidence:
        import oc_seat
        try:
            if sid.startswith("cc-"):
                import oc_claude_view
                status = oc_seat.oc_claude.status(sid)
                record = status["record"]
                path = oc_claude_view.transcript_path(sid, record)
                if path is None:
                    raise OSError("The Claude transcript is unavailable")
                records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
                result = claude_stall(record, records, now=time.time(), minutes=minutes)
                result["seat_phase"] = {"phase": status["phase"], "reasons": status["reasons"]}
            else:
                session = oc_seat.oc_get(f"/api/session/{sid}", timeout=20)
                active = oc_seat.oc_get("/api/session/active", timeout=20)
                if not isinstance(active, dict):
                    raise ValueError("Unexpected active-session mapping")
                result = opencode_stall(session, oc_seat.oc_messages(sid), active,
                                        oc_seat.own_shells(sid, session), now=time.time(), minutes=minutes)
                # Proxy facts are supporting evidence only, never the predicate.
                if result["stalled"]:
                    import oc_relay_marker
                    try:
                        result["relay_marker"] = oc_relay_marker.relay_marker(oc_seat.proxy_retry_state(sid), sid)
                    except Exception as exc:
                        result["relay_marker"] = f"unknown: proxy evidence read failed: {exc}"
            return known(result)
        except Exception as exc:
            return Evidence("unknown", detail=f"Stall observation failed: {exc}")


def opencode_first_error(messages: list[dict]) -> Evidence:
    import oc_client
    import oc_seat
    if any(oc_client.msg_tools(message) for message in messages):
        return known(False)
    idles = [message for message in messages if oc_client.msg_type(message) == "idle"]
    if len(idles) != 1 or oc_seat.outcome_of(messages) != "failed":
        return known(False)
    assistants = [message for message in messages if oc_client.msg_type(message) == "assistant"]
    latest = assistants[-1] if assistants else idles[-1]
    error = latest.get("error") or idles[-1].get("error")
    if isinstance(error, dict) and str(error.get("type", "")).startswith("provider.") and (
            not assistants or latest.get("finish") == "error"):
        return Evidence("available", True, f"{error['type']}: {error.get('message', '')}")
    return known(False)


def claude_first_error(result: dict | None, messages: list[dict]) -> Evidence:
    import oc_client
    if not result or not (result.get("is_error") and result.get("terminal_error")):
        return known(False)
    # These are the host's provider-specific categories; context, budget,
    # configuration, unknown and authorized interrupts are not inferred to be one.
    if result.get("category") not in ("capacity_quota", "native_api", "auth", "financial_entitlement"):
        return known(False)
    if any(oc_client.msg_tools(message) for message in messages):
        return known(False)
    users = [message for message in messages if oc_client.msg_type(message) == "user"]
    if not users or not users[0].get("id"):
        return Evidence("unknown", detail="The first Claude input id is unavailable")
    answered = result.get("user_message_uuids") or [result.get("user_message_uuid")]
    if users[0]["id"] not in answered:
        return known(False)
    if any(message.get("finish") == "stop" for message in messages if oc_client.msg_type(message) == "assistant"):
        return known(False)
    return Evidence("available", True, f"{result['category']}: {result.get('terminal_reason') or result.get('subtype')}")


def quick_cast_agent(agent: str | None) -> str | None:
    """Use an exact quick twin without changing a registered rung's model or backend pin."""
    import agent_catalog
    from oc_backend import agent_front_matter
    if agent is None or agent.startswith("quick-") or not re.fullmatch(r"[A-Za-z0-9-]+", agent):
        return agent
    quick = f"quick-{agent}"
    if agent_catalog.get_agent(quick) is None:
        return agent
    if agent_catalog.get_agent(agent) is not None:
        rung = agent_front_matter(agent)
        if not rung["model"] or rung != agent_front_matter(quick):
            return agent
    return quick


def agent_list(value: str, flag="--agent") -> list[str]:
    agents = [entry.strip() for entry in value.split(",") if entry.strip()]
    require(bool(agents), f"{flag} must name an ordered list")
    return [quick_cast_agent(agent) for agent in agents]


def step_up_agents(value: str | None) -> list[str]:
    return [] if value in (None, "none") else agent_list(value, "--step-up-agent")


def cast_from_args(args) -> dict:
    return {"step_down": agent_list(args.agent), "step_up": step_up_agents(args.step_up_agent),
            "implementer": quick_cast_agent(args.implementer_agent), "finder": quick_cast_agent(args.finder_agent),
            "adjudicator": quick_cast_agent(args.adjudicator_agent),
            "piece_check": step_up_agents(getattr(args, "piece_check_agent", None))}


def validate_cast(cast: dict, runtime: Runtime) -> None:
    from oc_backend import SeatError
    singles = [cast[key] for key in ("implementer", "finder", "adjudicator") if cast[key] is not None]
    for agent in dict.fromkeys(cast["step_down"] + cast["step_up"] + cast.get("piece_check", []) + singles):
        try:
            runtime.validate_agent(agent)
        except (SystemExit, SeatError) as exc:
            detail = str(exc) if isinstance(exc, SeatError) or isinstance(exc.code, str) else (
                f"quick-seat validation exited with code {exc.code}")
            raise FormError(f"Relay cast refused {agent!r}: {detail}; use a registered quick-* agent") from None


# @beacon[
#   id=oc-relay@validate_start,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Validates arming by scanning series children for the leg-1 header, reading and parsing the live standing prompt (pieces, standing lines, sha256), checking piece-check ruling and contract windows, scanning audit Dock children by title_role and slot tokens, and verifying git base and cast.,
# ]
def validate_start(args, runtime: Runtime) -> dict:
    """Validate arming, including scratch outside Git; the selected-runner warning never stops it."""
    require(bool(args.audit) != bool(args.round), "Give exactly one of --audit and --round")
    require(1 <= args.legs <= 16, "--legs is between 1 and 16")
    require(not (args.lump and args.lump_with), "--lump and --lump-with are alternatives")
    require(bool(args.audit) or not (args.lump or args.lump_with or args.overlap),
            "Lumping and overlap use --audit")
    scratch = str(Path(args.scratch or f"/tmp/opencode/{series_core(args.program)}").expanduser().resolve())
    records_root = Path(scratch) / "relay" / series_core(args.series)
    repository = scratch_git_repository(records_root)
    require(repository is None, f"Scratch root {records_root} is inside Git work tree {repository}")
    runtime.read(args.series)
    children = runtime.children(args.series)
    first = []
    for child in children:
        name, note = runtime.read(child["uuid"])
        try:
            block = parse_leg_header(note)
        except FormError:
            continue
        if block["series_leg"]["leg"] == 1:
            first.append((child["uuid"], name, block["series_leg"]))
    require(len(first) == 1, "The series dock must contain its first leg header")
    socket, _, h = first[0]
    require(h["program"] == args.program, "The first leg header names a different program")
    _, prompt = runtime.read(h["standing_prompt"]["ap"])
    parsed = parse_piece_block(prompt)
    pieces = parsed["pieces"]
    for piece in pieces:
        if piece["check"] == "after":
            pid = piece["id"]
            require(any(p["id"] != pid and depends_on(p["id"], {pid}, pieces) for p in pieces),
                    f"{pid}: check: after needs a dependant in this series")
    standing_lines(prompt)
    digest = prompt_sha256(prompt)
    expected = h["standing_prompt"]["sha256"]
    if digest != expected:
        print(f"Standing prompt sha256: {digest}\nFirst header sha256: {expected}", flush=True)
        raise FormError("The first header's standing prompt sha256 differs")
    selected = next_seat(pieces, set())
    require(h["pieces"] == selected["pieces"] and h["role"] == selected["role"],
            "The first header's pieces and role must equal the next-seat run")
    import relay_piece_checks
    piece_check = relay_piece_checks.validate_piece_check_arming(args, runtime, parsed, prompt)
    cast = cast_from_args(args)
    require(cast["implementer"] is not None or not any(p["id"] == "P0" or p["route"] == "frontier"
                                                    for p in parsed["pieces"]),
            "--implementer-agent is required for P0 or a frontier piece")
    audit_sockets = {}
    if args.audit:
        require(bool(args.finder_agent and args.adjudicator_agent), "--audit needs both audit agents")
        import oc_seat
        runtime.read(args.audit)
        for child in runtime.children(args.audit):
            name, note = runtime.read(child["uuid"])
            role = oc_seat.title_role(name, note)
            key = {"FINDINGS AUDITOR": "finder", "ADJUDICATOR": "adjudicator"}.get(role)
            if key:
                require(all(token in note for token in ("‹relay:base›", "‹relay:head›", "‹relay:prescreen›")),
                        f"The {key} socket is missing an audit slot token")
                audit_sockets[key] = child["uuid"]
        require(set(audit_sockets) == {"finder", "adjudicator"}, "The audit dock needs both prepared audit sockets")
    if args.lump_with:
        prior = read_series(args.lump_with)
        require(prior.get("audit", {}).get("verdict") == "deferred", "--lump-with requires a deferred series audit")
    validate_cast(cast, runtime)
    worktree = str(Path(args.worktree or os.getcwd()).expanduser().resolve())
    p0 = any(p["id"] == "P0" for p in parsed["pieces"])
    paths = parsed["series"]["acceptance_files"]
    base = git_facts(worktree, None, acceptance_files=paths, baseline_worktree=False,
                     check_acceptance=bool(paths) and not p0)
    if not p0:
        require_committed_acceptance(paths, base)
    head = base.value["head"] if base.status == "available" else None
    baseline = None if p0 else acceptance_baselines(parsed, base)
    recordings = ([record_acceptance("arming", {}, baseline["value"], paths, head)]
                  if paths and baseline is not None else [])
    options = vars(args).copy()
    options["worktree"] = worktree
    options["scratch"] = scratch
    runner = parsed["series"]["tests"]["run"]
    try:
        words = shlex.split(runner)
    except ValueError:
        words = []  # A shell expression that shlex cannot read adds no new arming condition.
    operands = words[1:]
    if words and Path(words[0]).name in ("bash", "sh", "python", "python3", "node") and "--test" not in words:
        operands = operands[1:]  # The interpreter's runner script is not a test selection.
    test_roots = {path.partition("/")[0] for path in parsed["series"]["tests"]["paths"]}
    if any(not word.startswith("-") and ("/" in word or any(c in word for c in "*?[")
                                         or word in test_roots or word.endswith((".py", ".js", ".cjs", ".mjs")))
           for word in operands):
        print("Warning: series.tests.run names a path or glob; each appended selection reruns the lane: "
              + runner.replace("\n", " ").replace("\r", " "), flush=True)
    return {"revision": 0, "series": f"[ap:{series_core(args.series)}]",
            "program": args.program, "unit": h["unit"], "n": h["series"], "standing_prompt": h["standing_prompt"],
            "clause": h["clause"], "first_header": h, "plan": parsed, "options": options,
            "record_format": 1 if getattr(args, "records", None) == "legacy" else 3,
            "cast": cast, "audit_sockets": audit_sockets,
            "piece_check": piece_check, "piece_checks": [], "piece_check_phase": None,
            "base": head, "head": head, "credited_head": head,
            "initial_git": {"status": base.status, "detail": base.detail},
            "acceptance_baselines": baseline, "acceptance_recordings": recordings,
            "audit": {"verdict": "none"}, "prescreen": None,
            "lumped_records": [prior] if args.lump_with else [],
            "done": [], "reopened": {}, "spills": {}, "pending": {}, "addenda": [], "flags": [],
            "reopen_orders": [], "ordered_hand_ups": [],
            "cancel_requested": False, "ruling": None, "outcome": None, "report": None, "created": utc_now(),
            "standing_lines": standing_lines(prompt),
            "owner_pid": None, "owner_start": None, "owner_boot_id": None,
            "legs": [{"leg": 1, "socket": socket, "header": h, "session": None, "phase": "prepared",
                      "agent": None, "start": None, "end": None, "checks": []}]}


def receipt_evidence(note: Evidence, runner: str) -> Evidence:
    """Pure legacy evidence-reader utility; live relay evaluation uses recorded_receipts instead."""
    if note.status != "available":
        return Evidence("unknown", detail="The socket's receipt citations could not be read")
    # Earlier evaluations can contain receipt-like telemetry keys. Exclude
    # only the relay's complete facts fences, not the worker's receipt lines.
    lines = note.value.splitlines(keepends=True)
    for fence in reversed(yaml_fences(note.value)):
        if fence.body.partition("\n")[0].rstrip() == "facts:":
            lines[fence.start:fence.end + 1] = ["\n"]
    paths = re.findall(r"(?im)^\s*(?:[-*]\s*)?receipt(?: file)?\s*[:→]\s*[`'\"]?([^`'\"\n]+\.json)", "".join(lines))
    if not paths:
        return Evidence("n/a", detail="The companion runner writes no tree receipt") if "scripts/run_tests.sh" in runner else Evidence(
            "unknown", detail="No tree receipt can be read for the configured runner")
    trees = []
    try:
        for path in paths:
            data = json.loads(Path(path.strip()).read_text(encoding="utf-8"))
            tree = data.get("tree_hash") or data.get("tree")
            if not isinstance(tree, str):
                raise ValueError(f"No tree hash in the cited receipt: {path}")
            trees.append(tree)
        return known(trees)
    except (OSError, ValueError, TypeError) as exc:
        return Evidence("unknown", detail=f"Receipt read failed: {exc}")


def recorded_receipts(state, leg_num):
    """Verified tree measurements from committed test-run artifact references, not receipt prose."""
    runs = [row for row in state.get("test_runs") or [] if row["leg_num"] == leg_num and row["scope_kind"] == "landing"]
    if not runs:
        return Evidence("n/a", detail="The companion runner writes no worker tree receipt") if (
            "scripts/run_tests.sh" in state["plan"]["series"]["tests"]["run"]) else Evidence(
                "unknown", detail="No structured tree measurement is recorded for the configured runner")
    trees = []
    current_attempt = next((leg.get("handup_attempt") for leg in state["legs"] if leg["leg"] == leg_num), None)
    try:
        for row in runs:
            raw = Path(row["artifact_path"]).read_bytes()
            require(hashlib.sha256(raw).hexdigest() == row["artifact_sha256"],
                    f"Test artifact hash mismatch: {row['artifact_path']}")
            measurement = json.loads(raw)["test_run"]
            if (measurement.get("recorded_by") == "relay_owner"
                    and measurement.get("handup_attempt") != current_attempt):
                continue
            tree = measurement.get("tree_hash")
            if tree is not None:
                require(isinstance(tree, str), "A structured tree measurement must be text")
                trees.append(tree)
        return known(trees) if trees else Evidence("n/a", detail="No structured tree witness applies")
    except (OSError, ValueError, TypeError, KeyError) as error:
        return Evidence("unknown", detail=f"Structured test artifact unavailable: {error}")


def token_total(calls: list[dict]) -> int | None:
    values = [call.get(key) for call in calls for key in ("input_uncached", "cache_read", "cache_write", "output")]
    return sum(values) if all(isinstance(n, int) for n in values) else None


def run_command(command: str, worktree: str) -> Evidence:
    """One command runner for C8 and the pre-screen, with no relay timeout."""
    began = time.time()
    try:
        result = subprocess.run(["bash", "-c", command], cwd=worktree, capture_output=True, text=True)
    except (OSError, UnicodeError) as exc:
        return Evidence("unknown", detail=f"The command could not be read: {exc}")
    return known({"run": command, "exit": result.returncode, "stdout": result.stdout,
                   "stderr": result.stderr, "started_at": began, "ended_at": time.time()})


# @beacon[
#   id=oc-relay@record_test_measurement,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Stages a command measurement as immutable hashed evidence and commits its selector, exit, declared counts and duration through RelayStore; no runner-output regex supplies a fact.,
# ]
def record_test_measurement(state, observation, *, scope, leg_num=None, selector=None, relay_run=None):
    """Commit a command's structured measurement and a hashed artifact; never guess counts from stdout."""
    if observation.status != "available" or not isinstance(observation.value.get("exit"), int):
        return observation
    value = observation.value
    payload = {"test_run": {**value, "selector": selector or value.get("run")}}
    digest = hashlib.sha256(file_records.canonical_json(payload)).hexdigest()
    run_id = f"{series_core(state['series'])}-{scope}-{leg_num or 0}-{digest}"
    artifact = file_records.write_artifact(series_records_root(state) / "evidence" / "tests" / f"{run_id}.json", payload)
    with contextlib.ExitStack() as stack:
        run = relay_run
        if run is None:
            db = stack.enter_context(Store.open(state.get("_store_path")))
            run = RelayRun(state["series"], store=db)
        reader = run.store if run.store.path is None else stack.enter_context(Store.reader(run.store.path))
        previous = room_data(Room.over(reader).relay_test_runs(
                run.series, leg_num=leg_num, scope_kind=scope, limit=2**63 - 1))["items"]
        row = next((item for item in previous if item["run_id"] == run_id), None)
        if row is None:
            counts = value.get("counts") or {}
            row = run.writer.record_test_run(
                run.series, run_id=run_id, leg_num=leg_num, scope_kind=scope,
                test_selector=selector or value.get("run") or "Command measurement",
                exit_code=value["exit"], passed=counts.get("passed", 0), failed=counts.get("failed", 0),
                errors=counts.get("errors", 0),
                duration_s=max(0, (value.get("ended_at") or 0) - (value.get("started_at") or 0)),
                artifact_path=artifact["file"], artifact_sha256=artifact["sha256"])
    return known({**value, "test_run": {**row, "counts_available": all(
        key in (value.get("counts") or {}) for key in ("passed", "failed", "errors"))}})


@contextlib.contextmanager
def measured_claims(state, runtime, git, *, leg_num=None, scope="landing", relay_run=None):
    with runtime.claim_batch(git, state["options"]["worktree"]) as execute:
        def measured(item, pin):
            observation = execute(item, pin)
            if observation.status == "available" and git.status == "available":
                attempt = next((leg.get("handup_attempt") for leg in state["legs"] if leg["leg"] == leg_num), None)
                observation = known({**observation.value, "tree_hash": git.value.get("tree"),
                                     "recorded_by": "relay_owner", "handup_attempt": attempt})
            return record_test_measurement(state, observation, scope=scope, leg_num=leg_num,
                                            selector=item["run"], relay_run=relay_run)
        yield measured


# ------------------------------------------------- relay records (U4: evidence once)

EXCERPT_LINES = 12
EXCERPT_CHARACTERS = 2000
GREEN_EXCERPT_LINES = 2
GREEN_EXCERPT_CHARACTERS = 480


def record_format_of(state) -> int:
    """The persisted format field decides every subsequent writer; a state without it is legacy."""
    value = state.get("record_format") if isinstance(state, dict) else None
    return value if value in (2, 3) else 1


def series_records_root(state: dict) -> Path:
    """The absolute series scratch root shared by staged runs and evidence files."""
    return (Path(state["options"].get("scratch") or f"/tmp/opencode/{series_core(state['program'])}").expanduser().resolve()
            / "relay" / series_core(state["series"]))


def scratch_git_repository(root: Path) -> str | None:
    """The one arming refusal: resolve an existing ancestor to its enclosing Git work tree."""
    root = root.expanduser().resolve()
    while not root.is_dir() and root != root.parent:
        root = root.parent
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                            capture_output=True, text=True, timeout=30)
    return result.stdout.strip() if result.returncode == 0 else None


def development_artifact_lists(runtime: Runtime, program: str) -> list:
    """Use the seal cleanup's existing list-name grammar, not a second inventory."""
    import oc_dev_artifacts
    return [child for child in runtime.children(program)
            if oc_dev_artifacts.development_list(child.get("name") or "")]


# @beacon[
#   id=oc-relay@register_series_artifacts,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Scans live program children by title for the Development artifacts list, reads its note to deduplicate paths, and appends the series scratch root with at seal release; swallows write errors into a warning without stopping arming.,
# ]
def register_series_artifacts(state: dict, runtime: Runtime) -> None:
    """List the series files with release at seal; failure leaves arming successful."""
    import oc_dev_artifacts as artifacts
    root = series_records_root(state)
    row = (f"{root} · relay series {state['series']} records: staged runs, phase artifacts "
           "and evidence files that published locators name · at seal")
    try:
        lists = development_artifact_lists(runtime, state["program"])
        if len(lists) > 1:
            raise RuntimeError("More than one Development artifacts list")
        if lists:
            handle = lists[0].get("uuid") or lists[0].get("id")
            _, note = runtime.read(handle)
            for item in artifacts.listed_roots(note):
                try:
                    if artifacts.path_key(item["path"]) == artifacts.path_key(root):
                        return
                except ValueError:
                    continue  # An unrelated malformed row does not prevent this exact listing.
            runtime.append(handle, "- " + row + "\n")
        else:
            runtime.capture(state["program"], artifacts.LIST_NAME, "- " + row + "\n")
    except Exception as error:
        detail = str(error).replace("\n", " ")
        print(f"Warning: relay artifact registration failed ({detail}); add this row by hand: {row}", flush=True)


# @beacon[
#   id=oc-relay@retained_artifacts,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Reports retained relay scratch roots from Room.relay_series by checking runtime.sealed_program, scanning live program children by title for the Development artifacts list, reading that note and parsing listed_roots (swallowing per-program read errors into unknown); writes and deletes nothing.,
# ]
def retained_artifacts(args, *, runtime: Runtime | None = None) -> int:
    """Read-only missed-deletion report for the existing seal cleanup and P2's nightly caller."""
    import oc_dev_artifacts as artifacts
    runtime = runtime or Runtime()
    rows, errors, programs = [], [], {}
    with Store.reader() as reader:
        series_rows = room_data(Room.over(reader).relay_series(limit=2**63 - 1))["items"]
    for series_row in series_rows:
        try:
            state = {"series": series_row["series_ap"], "program": series_row["program_ap"],
                     "options": {"scratch": series_row["scratch_path"]}}
            root = series_records_root(state)
            if not root.exists():
                continue
            program = state["program"]
            if program not in programs:
                sealed, why, listed = "unknown", "Program record could not be read", None
                try:
                    sealed, why = runtime.sealed_program(program)
                    lists = development_artifact_lists(runtime, program)
                    listed = []
                    if len(lists) == 1:
                        _, note = runtime.read(lists[0].get("uuid") or lists[0].get("id"))
                        for row in artifacts.listed_roots(note):
                            try:
                                listed.append(artifacts.path_key(row["path"]))
                            except ValueError:
                                pass
                except Exception as error:
                    why = str(error).replace("\n", " ")
                    listed = None
                programs[program] = sealed, why, listed
            sealed, why, listed = programs[program]
            membership = artifacts.path_key(root) in listed if listed is not None else None
            size = sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
            problems = []
            if sealed == "sealed":
                problems.append("root outlived the program's seal")
            elif sealed == "unknown":
                problems.append("program seal status unknown: " + why)
            if membership is None:
                problems.append("program artifact listing unknown: " + why)
            elif not membership:
                problems.append("root not listed on the program's Development artifacts list")
            rows.append({"series": state["series"], "program": program, "root": str(root), "bytes": size,
                         "sealed": sealed, "listed": membership, "problem": "; ".join(problems)})
        except Exception as error:
            errors.append(f"{series_row['series_ap']}: {str(error).replace(chr(10), ' ')}")
    report = {"roots": rows, "errors": errors}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        for row in rows:
            print(f"{row['series']} · {row['program']} · {row['root']} · {row['bytes']} bytes · "
                  f"{row['sealed']} · listed: {row['listed']} · {row['problem'] or 'retained until seal'}")
        for error in errors:
            print("Unknown retained root: " + error)
        if not rows and not errors:
            print("No retained relay roots.")
    return 1 if errors or any(row["problem"] for row in rows) else 0


def stage_record_artifact(store: RelayRun, state: dict, relative: str, payload: dict) -> dict:
    """Stage immutable evidence before committing its typed publication reference."""
    return file_records.write_artifact(series_records_root(state) / relative, payload)


def artifact_entry_note(state: dict, record: dict, artifact: dict, payload: dict) -> str:
    """Identity, whole-file digest and actual collection counts, never a count of object keys."""
    index = {}
    for key in sorted(payload):
        if key == "relay_record":
            continue
        value = payload[key]
        row = {"json_path": [key]}
        if isinstance(value, list):
            row["count"] = len(value)
        elif isinstance(value, dict):
            if isinstance(value.get("items"), list):
                row["count"] = len(value["items"])
            else:
                counts = {name: len(value[name]) for name in sorted(value) if isinstance(value[name], list)}
                if counts:
                    row["counts"] = counts
        index[key] = row
    return (fenced_note({"relay_record": record}) + fenced_note({"artifact": artifact})
            + fenced_note({"index": index})
            + f"\nRaw files are kept under {series_records_root(state)} until the seal of {state['program']}; "
              "after that release this record keeps the identity, counts and SHA-256 only, "
              "and its file locators no longer resolve.\n")


# @beacon[
#   id=oc-relay@evidence,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Prints the exact selected value from a file locator and reports missing or different evidence without refusing available output; writes nothing and starts nothing.,
# ]
def evidence(args) -> int:
    """The read-only locator reader; available output is printed even when verification fails."""
    locator = json.loads(args.locator)
    raw, problem = file_records.read_locator(locator)
    if raw is not None:
        # No print-added newline: strings and canonical values round-trip exactly.
        sys.stdout.write(raw.decode("utf-8"))
    if problem:
        print(problem, file=sys.stderr)
    return 1 if problem else 0


def relay_identity(note: str, key: str) -> dict | None:
    """The first relay identity fence of a note, or None; never a loose title match."""
    for fence in yaml_fences(note):
        try:
            value = yaml.safe_load(fence.body)
        except yaml.YAMLError:
            continue
        if isinstance(value, dict) and isinstance(value.get(key), dict):
            return value[key]
    return None


def closing_excerpt(text: str, *, lines: int, characters: int) -> tuple[str, int, int]:
    """A source-suffix excerpt with its original counts: (tail, line count, character count).

    Lines are counted with splitlines(), characters with Python string length,
    and the tail preserves the source's own line endings through
    splitlines(keepends=True), bounded to the last `lines` lines and at most
    `characters` characters. The counts describe the retained body, never the
    tail; this is an excerpt rule for publication, not a read limit.
    """
    kept = text.splitlines(keepends=True)
    tail = "".join(kept[-lines:])
    if len(tail) > characters:
        tail = tail[-characters:]
    return tail, len(text.splitlines()), len(text)


def diff_stat_total(stat) -> str:
    """The one-line diff-stat total; the complete stat and inventory stay in evidence."""
    lines = [line for line in (stat or "").splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def done_when_items(ctx: Landing) -> object:
    """The eligible C8 items in claim_items order, as projection metadata only.

    With no valid addendum the collection is unavailable, never a guessed list
    of claimed work. It changes neither which commands run nor which pieces
    are credited.
    """
    if ctx.addendum is None:
        return {"status": "unavailable", "detail": "The addendum could not be read"}
    try:
        claimed = set(ctx.addendum["pieces_done"])
    except (KeyError, TypeError):
        return {"status": "unavailable", "detail": "The addendum's claimed pieces could not be read"}
    return [{"piece": pid, "id": item["id"], "kind": item["kind"], "run": item["run"],
             "expect": item["expect"]}
            for pid, item in claim_items(ctx.plan["pieces"], claimed, ctx.done)]


def output_fields(run: dict | None, *, lines: int, characters: int) -> dict:
    """Excerpt fields for one observed run: original counts, closing tail, exit, excerpted.

    Unavailable channels and exits read unknown, never an empty string or zero;
    any actually available partial channel is retained; excerpted is false only
    when no excerpt could be made at all, and it never turns an unknown
    observation into an available one.
    """
    fields = {}
    excerpted = False
    for channel in ("stdout", "stderr"):
        text = run.get(channel) if isinstance(run, dict) else None
        if isinstance(text, str):
            tail, count, width = closing_excerpt(text, lines=lines, characters=characters)
            fields[f"{channel}_lines"], fields[f"{channel}_chars"], fields[f"{channel}_tail"] = count, width, tail
            excerpted = True
        else:
            fields[f"{channel}_lines"] = fields[f"{channel}_chars"] = fields[f"{channel}_tail"] = "unknown"
    exit_code = run.get("exit") if isinstance(run, dict) else None
    fields["exit"] = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else "unknown"
    fields["excerpted"] = excerpted
    return fields


def issue_row(item: dict, run: dict | None, state: str, evidence: str, *,
              artifact=None, payload=None) -> dict:
    """One actionable item: exact identity and counts; format 3 uses a file locator, not a tail."""
    row = {"id": item.get("id"), "piece": item.get("piece"), "kind": item.get("kind"),
           "run": item.get("run"), "expect": item.get("expect"), "result": state,
           **output_fields(run, lines=EXCERPT_LINES, characters=EXCERPT_CHARACTERS)}
    if artifact is not None:
        row = {key: value for key, value in row.items() if not key.endswith("_tail") and key != "excerpted"}
        if state == "not_reached":
            # There was no observed channel. The exact command and expectation
            # remain in this item's verified metadata locator, rather than
            # repeating long commands and six unknown-count fields.
            row = {key: row[key] for key in ("id", "piece", "kind", "result")}
        section = "claims" if isinstance(run, dict) else "done_when_items"
        entries = payload["facts"][section]
        position = next(index for index, entry in enumerate(entries) if entry.get("id") == item.get("id"))
        row["evidence"] = file_records.file_locator(
            evidence, item.get("id"), artifact, payload, ["facts", section, position])
    elif isinstance(run, dict):
        row["evidence"] = {"handle": evidence, "section": "facts.claims", "key": item.get("id")}
    else:
        # An unavailable run's retained explanation is the C8 record in evidence.
        row["evidence"] = {"handle": evidence, "section": "facts.checks", "key": "C8"}
    return row


def done_when_summary(facts: dict, result: dict, evidence: str, *,
                      artifact=None, payload=None) -> tuple[dict, list]:
    """Counts plus every red or unknown item, classified with the existing claim_matches.

    An item after C8's early return is explicitly not reached, never green; format
    3 lists those actionable items too and locates both complete item and run sets. A
    valid eligible item with an unavailable run is unknown; when C8 itself was
    not reached the counts say so instead of inventing green items.
    """
    items = facts.get("done_when_items")
    if not isinstance(items, list):
        detail = items.get("detail", "") if isinstance(items, dict) else ""
        return {"status": "unavailable",
                "detail": detail or "The done-when item collection is unavailable"}, []
    counts = {"eligible": len(items), "attempted": 0, "green": 0, "red": 0, "unknown": 0, "not_reached": 0}
    issues = []
    c8 = next((check for check in result.get("checks") or [] if check.get("id") == "C8"), None)
    executed = c8 is not None and c8.get("status") != "n/a"
    claims = {run.get("id"): run for run in facts.get("claims") or [] if isinstance(run, dict)}
    red_position = None
    if executed:
        for position, item in enumerate(items):
            run = claims.get(item.get("id"))
            if run is not None and not claim_matches(item, run):
                red_position = position
                break
    for position, item in enumerate(items):
        if not executed or (red_position is not None and position > red_position):
            state = "not_reached"
        else:
            run = claims.get(item.get("id"))
            if run is None:
                state = "unknown"
            elif claim_matches(item, run):
                state = "green"
            else:
                state = "red"
        counts[state] += 1
        if state != "not_reached":
            counts["attempted"] += 1
        if state in ("red", "unknown") or (artifact is not None and state == "not_reached"):
            issues.append(issue_row(item, claims.get(item.get("id")) if state != "not_reached" else None,
                                    state, evidence, artifact=artifact, payload=payload))
    if not executed:
        counts["detail"] = ("C8 was not reached" if c8 is None
                            else (c8.get("detail") or "C8 was reached but did not execute commands"))
    if artifact is not None:
        counts["items"] = file_records.file_locator(evidence, "C8", artifact, payload,
                                                    ["facts", "done_when_items"])
        counts["runs"] = file_records.file_locator(evidence, "C8", artifact, payload, ["facts", "claims"])
    return counts, issues


def compact_leg_summary(facts: dict, result: dict, evidence: str, *,
                        artifact=None, payload=None) -> dict:
    """The compact facts summary a reading seat gets; never a second evidence authority.

    Base, head and tree preserve their availability; the git row carries a
    one-line diff-stat total and the changed-file count, with the complete
    stat and inventory in evidence. Each reached check is one row with its
    locator, no data body. Sessions and totals are the measured projection,
    not raw call or tool rows. Format 3 replaces note-section locators with exact
    file locators, retains actionable not-reached items and emits no output tails.
    """
    git_record = facts.get("git") or {}
    if git_record.get("status") == "available":
        value = git_record.get("value") or {}
        git = {"status": "available", "base": value.get("base"), "head": value.get("head"),
               "tree": value.get("tree"), "files": len(value.get("files") or []),
               "diff_stat": diff_stat_total(value.get("diff_stat"))}
    else:
        git = {"status": git_record.get("status", "unknown"), "detail": git_record.get("detail", "")}
    checks = [{"id": check.get("id"), "status": check.get("status"), "reason": check.get("reason", ""),
               "evidence": {"handle": evidence, "section": "facts.checks", "key": check.get("id")}}
              for check in result.get("checks") or []]
    if artifact is not None:
        for index, check in enumerate(checks):
            check["evidence"] = file_records.file_locator(evidence, check["id"], artifact, payload,
                                                         ["facts", "checks", index])
    counts, issues = done_when_summary(facts, result, evidence, artifact=artifact, payload=payload)
    return {"record_format": 3 if artifact is not None else 2,
            "leg": facts.get("leg"), "evaluation": facts.get("evaluation"),
            "evidence": evidence, "git": git, "sessions": facts.get("sessions"),
            "totals": facts.get("totals"), "checks": checks, "done_when": counts, "issues": issues}


def evaluation_record_payload(facts: dict, record: dict, addendum: dict | None = None,
                              departures: dict | None = None) -> dict:
    """The canonical evaluation value shared by stored-format notes and format-3 files.

    C8's run list and C10's integrity entries are the only normalized fields:
    their canonical bodies live at facts.claims and facts.git.value.integrity,
    and the published checks refer to them instead of serializing them again.
    The live table object and the operational state keep their values. The
    addendum snapshot retains this evaluation's own addendum and bounded
    Departures lines (never the whole leg note), keeping the multi-evaluation
    history addressable while the open summary shows only the final one.
    The body serializes without anchors or aliases, so a replay from the
    staged manifest reproduces the first publication byte for byte.
    """
    body = copy.deepcopy(facts)
    for check in body.get("checks") or []:
        if check.get("id") == "C8" and check.get("data") is not None:
            check["data"] = {"ref": "facts.claims"}
        elif check.get("id") == "C10" and check.get("data") is not None:
            check["data"] = {"ref": "facts.git.value.integrity"}
    payload = {"relay_record": record, "facts": body}
    if addendum is not None or departures is not None:
        payload["addendum_snapshot"] = {"addendum": addendum, "departures": departures}
    return payload


def evaluation_evidence_note(facts: dict, record: dict, addendum: dict | None = None,
                             departures: dict | None = None) -> str:
    """The unchanged format-2 canonical note, with C8 and C10 normalized once."""
    payload = evaluation_record_payload(facts, record, addendum, departures)
    return "".join(fenced_note({key: value}) for key, value in payload.items())


def evidence_dock_description(state: dict) -> str:
    """The evidence Dock's identity note; bulk evidence and narrative live under it, not on it."""
    return ("```yaml\n" + yaml.safe_dump(
        {"relay_evidence": {"record_format": record_format_of(state), "series": state["series"]}},
        sort_keys=False, allow_unicode=True) + "```\n")


_publication_lanes_guard = threading.Lock()
_publication_lanes = {}


def publication_lane(store):
    """Serialize concurrent in-process mirror creation without a file, transaction escape hatch or lease."""
    key = (str(store.store.path), store.series)
    with _publication_lanes_guard:
        return _publication_lanes.setdefault(key, threading.RLock())


# @beacon[
#   id=oc-relay@ensure_evidence_home,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Serializes in-process evidence-Dock creation, scans live series children notes for matching relay_evidence YAML identity on lost acknowledgement, creates the Dock if absent, and commits evidence_home_ap.,
# ]
def ensure_evidence_home(store: RelayRun, runtime: Runtime, *, journal: bool = True) -> str:
    """The one-way evidence mirror; a lost capture is adopted by exact identity, not its title."""
    with publication_lane(store):
        return find_evidence_home(store, runtime, journal=journal)


def find_evidence_home(store, runtime, *, journal):
    state = store.read()
    home = (state.get("records") or {}).get("evidence_home")
    if home:
        return home
    for child in runtime.children(state["series"]):
        _, note = runtime.read(child["uuid"])
        identity = relay_identity(note, "relay_evidence")
        if (identity and identity.get("series") == state["series"]
                and identity.get("record_format") == record_format_of(state)):
            home = child["uuid"]
            break
    if home is None:
        home = runtime.create_dock(state["series"], f"🧾 Evidence · S{state['n']}", evidence_dock_description(state))
    if journal:
        store.writer.update_series(store.series, evidence_home_ap=home)
    return home


# @beacon[
#   id=oc-relay@publish_evidence_item,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Scans live evidence-home children notes for a matching relay_record YAML key for lost-acknowledgement recovery; format-2 pre-screens complete exact prefixes via capture_in_parts while format-3 entries require an exact single-capture body.,
# ]
def publish_evidence_item(runtime: Runtime, home: str, name: str, record: dict, body: str) -> str:
    """Publish by key; pre-screen items complete an exact prefix using bounded writes.

    A same-key item with a different body is a publication error, never an
    overwrite. Only pre-screen records use parts and prefix recovery;
    evaluation and report evidence retain their existing exact-body behavior.
    Format-3 entries are small complete captures, never multipart records.
    A lost capture or append acknowledgement is recovered by reading back.
    """
    prescreen = record.get("kind") == "prescreen" and record.get("record_format") != 3
    for child in runtime.children(home):
        _, note = runtime.read(child["uuid"])
        identity = relay_identity(note, "relay_record")
        if identity and identity.get("key") == record["key"]:
            if prescreen:
                if not body.startswith(note):
                    raise RuntimeError(
                        f"Evidence publication conflict: {record['key']} is already retained with a different body")
                if note != body:
                    capture_in_parts(runtime, home, name, body[len(note):],
                                     handle=child["uuid"], limit=PRESCREEN_PART_BYTES)
                return child["uuid"]
            if (note != body if record.get("record_format") == 3 else note.strip() != body.strip()):
                raise RuntimeError(
                    f"Evidence publication conflict: {record['key']} is already retained with a different body")
            return child["uuid"]
    if prescreen:
        return capture_in_parts(runtime, home, name, body, limit=PRESCREEN_PART_BYTES)
    return runtime.capture(home, name, body)


# @beacon[
#   id=oc-relay@publish_compact_evaluation,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Reads the live leg socket note, stages format-3 evidence JSON and publishes its evidence item before appending the compact leg summary (departures come from the committed hand-up), retaining file hashes and typed progress for recovery.,
# ]
def publish_compact_evaluation(store: RelayRun, runtime: Runtime, state: dict, leg: dict,
                               pending: dict, facts: dict, result: dict) -> None:
    """Publish the canonical evidence item first, then the compact leg summary.

    The evaluation is marked written only after both publications are
    acknowledged or read back as present: a lost acknowledgement anywhere
    leaves it unwritten with its evidence retained and adoptable by key and
    exact staged body. A BACK lands another evaluation on the same leg; each
    keeps its own evidence item and summary, and neither replaces the other.
    The summary serializes without anchors or aliases, like every record body.
    Format 3 first stages the canonical pending payload in a file, then captures
    its entry point, then appends one summary with no raw channel tails.
    """
    home = ensure_evidence_home(store, runtime)
    key = f"evaluation/{series_core(state['series'])}/{leg['leg']}/{pending['number']}"
    record = {"record_format": record_format_of(state), "kind": "evaluation", "series": state["series"], "key": key}
    name = f"🧾 Evidence · S{state['n']} · leg {leg['leg']} · evaluation {pending['number']}"
    _, note_text = runtime.read(leg["socket"])
    departures = {"status": "available", "detail": "",
                  "text": "\n".join((pending.get("addendum") or {}).get("departures") or [])}
    artifact, payload = None, None
    if record_format_of(state) == 3:
        # Snapshot once in the existing pending observation. A later authored
        # edit cannot change the bytes used to recover this evaluation.
        if "file_payload" not in pending:
            pending["file_payload"] = evaluation_record_payload(
                facts, record, pending.get("addendum"),
                {key: departures.get(key) for key in ("status", "detail", "text")})
            save_leg(store, leg)
        payload = pending["file_payload"]
        artifact = stage_record_artifact(
            store, state, f"evidence/evaluation/leg-{leg['leg']}-evaluation-{pending['number']}.json", payload)
    handle = (pending.get("evidence") or {}).get("handle")
    if artifact is not None:
        body = artifact_entry_note(state, record, artifact, payload)
        handle = publish_evidence_item(runtime, home, name, record, body)
        pending["evidence"] = file_records.file_locator(handle, key, artifact, payload, ["facts"])
        save_leg(store, leg)
    elif not handle:
        body = (artifact_entry_note(state, record, artifact, payload) if artifact is not None else
                evaluation_evidence_note(facts, record, addendum=pending.get("addendum"),
                                         departures={"status": departures["status"],
                                                     "detail": departures["detail"],
                                                     "text": departures.get("text")}))
        handle = publish_evidence_item(runtime, home, name, record, body)
        pending["evidence"] = (file_records.file_locator(handle, key, artifact, payload, ["facts"])
                               if artifact is not None else {"handle": handle, "key": key})
        save_leg(store, leg)
    summary = compact_leg_summary(facts, result, handle, artifact=artifact, payload=payload)
    text = "```yaml\n" + record_yaml({"facts": summary}) + "```\n"
    if artifact is not None:
        for fence in yaml_fences(note_text):
            value = relay_identity(fence.text, "facts")
            if (value and value.get("record_format") == 3 and value.get("leg") == facts.get("leg")
                    and value.get("evaluation") == facts.get("evaluation") and fence.text != text):
                raise RuntimeError(f"Summary publication conflict: {key} has a different body")
    if text not in note_text:
        runtime.append(leg["socket"], text)
    pending["written"] = True
    leg["facts"] = facts
    save_leg(store, leg)


# @beacon[
#   id=oc-relay@build_facts,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Builds measured leg and helper facts from the ledger and sole git reader; typed summaries go through RelayStore while complete raw measurement bodies stay immutable on disk.,
# ]
def build_facts(ctx: Landing, leg: dict) -> dict:
    facts = {"leg": leg["leg"], "ledger": evidence_record(ctx.ledger), "git": evidence_record(ctx.git),
             "receipts": evidence_record(ctx.receipts), "sessions": None, "totals": None, "tests": None,
             "last_errors": None, "claims": [], "attempts": leg.get("attempts", [])}
    if ctx.record_format in (2, 3):
        facts["done_when_items"] = done_when_items(ctx)
    if ctx.ledger.status != "available":
        return facts
    data = ctx.ledger.value
    sessions = []
    for session in data["sessions"]:
        calls = [call for call in data["calls"] if call["session_id"] == session["id"]]
        last = calls[-1] if calls else {}
        sessions.append({"id": session["id"], "backend": session["backend"], "agent": session.get("agent"),
                         "start": session.get("first_call"), "end": session.get("last_call"), "calls": len(calls),
                         "tokens": token_total(calls), "context": (last.get("context_tokens") if last.get("context_tokens") is not None
                                                                  else session.get("loaded_context"))})
    tests = []
    errors = []
    for tool in data["tools"]:
        if tool.get("class") == "tests":
            tests.append({"id": tool["id"], "session": tool["session_id"], "run": command_input(tool)[0],
                          "started_at": tool.get("started_at"), "ended_at": tool.get("ended_at"),
                          "exit_code": "n/a" if tool.get("backend") == "claude" else (
                              tool["exit_code"] if tool.get("exit_code") is not None else "unknown")})
        if tool.get("exit_status") and (tool.get("exit_code") not in (None, 0) or tool["exit_status"] == "error"):
            errors.append(str(tool["exit_status"]).splitlines()[0])
    errors += [str(call["error_code"]).splitlines()[0] for call in data["calls"] if call.get("error_code")]
    facts.update(sessions=sessions, totals={"calls": len(data["calls"]), "tokens": token_total(data["calls"])},
                 tests=tests, last_errors=errors, refreshed_at=data["refreshed_at"])
    # The raw ledger is staged as immutable evidence; these facts carry its measured projection.
    facts["ledger"] = {"status": "available", "detail": "", "refresh": data.get("refresh")}
    return facts


# @beacon[
#   id=oc-relay@append_evaluation_facts,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Commits typed evaluation progress before publishing leg evidence: formats 2 and 3 delegate to publish_compact_evaluation, while format 1 reads the live leg socket note for idempotency before appending YAML facts.,
# ]
def append_evaluation_facts(store: RelayRun, runtime: Runtime, leg: dict, payload: dict, result: dict) -> None:
    pending = leg["evaluation_pending"]
    if pending.get("written"):
        return
    if pending.get("evidence_error"):
        raise RelayError(pending["evidence_error"])
    facts = copy.deepcopy(payload)
    facts.update(evaluation=pending["number"], checks=result["checks"])
    pending.update(facts=facts, result=result)
    save_leg(store, leg)
    state = store.read()
    if record_format_of(state) in (2, 3):
        publish_compact_evaluation(store, runtime, state, leg, pending, facts, result)
        return
    text = "```yaml\n" + yaml.safe_dump({"facts": facts}, sort_keys=False, allow_unicode=True) + "```\n"
    _, note = runtime.read(leg["socket"])
    if text not in note:
        runtime.append(leg["socket"], text)
    pending["written"] = True
    leg["facts"] = facts
    save_leg(store, leg)


# @beacon[
#   id=oc-relay@start,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Requires relay migration, validates arming via validate_start, atomically creates the series and leg 1 through RelayStore, registers scratch artifacts on the program list, reads leg 1 before appending its hand-up instruction, and starts the detached owner.,
# ]
def start(args, *, runtime: Runtime | None = None) -> int:
    with RelayRun(args.series) as store:
        require_program_hold(getattr(args, "program", None))
        runtime = runtime or Runtime()
        state = validate_start(args, runtime)
        h, leg = state["first_header"], state["legs"][0]
        witness = RelayStore.current_owner_witness() if args.foreground else (None, None, None)
        store.writer.create_series(
            store.series, program_ap=state["program"], unit_ap=state["unit"],
            series_num=state["n"], clause_ap=state["clause"], first_header=h,
            standing_prompt_ap=state["standing_prompt"]["ap"],
            standing_prompt_sha256=state["standing_prompt"]["sha256"],
            worktree_path=state["options"]["worktree"], scratch_path=state["options"]["scratch"],
            branch=(git_facts(state["options"]["worktree"], None).value or {}).get("branch"),
            base_sha=state["base"], head_sha=state["head"], credited_head_sha=state["credited_head"],
            record_format=state["record_format"], lump_with_ap=state["options"].get("lump_with"),
            options=state["options"], cast=state["cast"], plan_series=state["plan"]["series"],
            pieces=state["plan"]["pieces"], standing_lines=stored_standing(state["standing_lines"]),
            piece_check=state["piece_check"], audit_sockets=state["audit_sockets"],
            initial_git=state["initial_git"], acceptance_baseline=state["acceptance_baselines"],
            acceptance_recordings=[acceptance_columns(item) for item in state["acceptance_recordings"]],
            owner_pid=witness[0], owner_start=witness[1], owner_boot_id=witness[2],
            initial_leg={"leg_num": 1, "socket_ap": leg["socket"], "header": h, "status": "prepared",
                         "role": h["role"], "assigned_pieces": h["pieces"], "base_sha": state["base"] or ""})
        register_series_artifacts(state, runtime)
        _, first_note = runtime.read(leg["socket"])
        instruction = handup_instruction(store.series, 1)
        if instruction not in first_note:
            runtime.append(leg["socket"], instruction)
        if args.foreground:
            return owner(store, runtime=runtime)
        spawn_owner(store)
    import oc_doorbell
    bg = oc_doorbell.background_how(oc_doorbell.nearest_runtime(os.environ)).replace("3600000", "7200000")
    print(f'Relay armed: {args.series}\n'
          f'bash {stable_entry("scripts/oc.sh", origin=__file__)} relay wait --series "{args.series}" --max 6900\n'
          f'🛎️ Run that wait {bg}, then end your turn.',
          flush=True)
    return 0


def report_records(state: dict) -> list[dict]:
    return [*state.get("lumped_records", []), state]


def lumped_projection(state: dict) -> dict:
    """Project both records through the one report writer, not a second report schema.

    The source series is kept on every combined row.
    """
    if not state.get("lumped_records"):
        return state
    state = copy.deepcopy(state)
    records = report_records(state)
    state["legs"] = [{**leg, "source_series": record["series"]} for record in records for leg in record["legs"]]
    state["plan"]["pieces"] = [{**piece, "source_series": record["series"]} for record in records
                               for piece in record["plan"]["pieces"]]
    state["spills"] = {pid: sum(record["spills"].get(pid, 0) for record in records)
                       for record in records for pid in record["spills"]}
    state["flags"] = [{**flag, "series": record["series"]} for record in records for flag in record["flags"]]
    state["base"] = (state.get("prescreen_run") or {}).get("base") or records[0]["base"]
    return state


def report_payload(state: dict, outcome: dict) -> dict:
    source_records = report_records(state)
    done_sets = {record["series"]: set(record["done"]) for record in source_records}
    check_stops = []
    for record in source_records:
        for leg in record["legs"]:
            for evaluation in leg.get("evaluations", []):
                result = evaluation.get("result") or {}
                if result.get("action") != "stop" or evaluation.get("abandoned"):
                    continue
                for cause in result.get("causes", []):
                    if cause["id"] == "C14a":
                        check_stops.append({"series": record["series"], "leg": leg["leg"],
                                            "evaluation": evaluation["number"], "exit_reason": result["reason"],
                                            "pieces": cause["data"]})

    def evidence_rows(field):
        return [{"series": record["series"], **entry} for record in source_records for entry in record.get(field, [])]

    state = lumped_projection(state)
    legs = []
    for leg in state["legs"]:
        value = leg.get("addendum") or {}
        facts = leg.get("git") or {}
        measured = leg.get("facts") or {}
        sessions = measured.get("sessions")
        totals = measured.get("totals") or {}
        tests = measured.get("tests")
        coded = [t["exit_code"] for t in tests or []]
        tally = ({"passed": sum(code == 0 for code in coded), "failed": sum(isinstance(code, int) and code != 0 for code in coded)}
                 if tests is not None and all(isinstance(code, int) for code in coded) else {"passed": "n/a", "failed": "n/a"})
        legs.append({"leg": leg["leg"], "socket": leg["socket"], "session": leg["session"],
                     "helpers": [s["id"] for s in sessions if s["id"] not in leg.get("own_sessions", [leg["session"]])]
                                if sessions is not None else None,
                     "agent": leg["agent"], "role": leg["header"]["role"], "start": leg["start"], "end": leg["end"],
                     "calls": totals.get("calls"), "tokens": totals.get("tokens"), "landing": leg.get("landing", value.get("landing")),
                     "pieces_done": value.get("pieces_done"), "credited": leg.get("credited"), "confidence": value.get("confidence"),
                     "flag": value.get("flag"), "head": facts.get("head"), "tests": tally,
                      "checks": leg["checks"], "attempts": leg.get("attempts", []), "switches": leg.get("switches", [])})
        if leg.get("source_series"):
            legs[-1]["series"] = leg["source_series"]
    pieces = []
    for piece in state["plan"]["pieces"]:
        relevant = [leg.get("addendum") or {} for leg in state["legs"]
                    if piece["id"] in (leg.get("addendum") or {}).get("pieces_done", []) and
                    (not piece.get("source_series") or leg.get("source_series") == piece["source_series"])]
        pieces.append({"id": piece["id"], "risk": piece["risk"],
                       "done": piece["id"] in done_sets[piece.get("source_series", state["series"])],
                       "spills": state["spills"].get(piece["id"], 0),
                       "confidence": relevant[-1]["confidence"] if relevant else None,
                       "done_when_unsure": [item for value in relevant for item in value["done_when_unsure"]],
                       "departures": sum(len(value["departures"]) for value in relevant),
                        "step_up": piece["id"] in state["pending"], "verdict_findings": None, "departures_reversed": None})
        if piece.get("source_series"):
            pieces[-1]["series"] = piece["source_series"]
    judgment = []
    for leg in state["legs"]:
        if value := leg.get("addendum"):
            judgment.append({"leg": leg["leg"], **{field: value[field] for field in (
                "new_facts", "dead_ends", "stale", "doubts", "departures", "flag_detail")}})
            if leg.get("source_series"):
                judgment[-1]["series"] = leg["source_series"]
    facts = state.get("series_git") or {}
    payload = {"series_report": {
        "series": {"program": state["program"], "unit": state["unit"], "n": state["n"],
                   "standing_prompt": state["standing_prompt"], "base": state["base"], "head": state["head"],
                   "credited_head": state["credited_head"],
                   "lumped_with": state["options"].get("lump_with")},
        "cast": {**state["cast"], "step_down": state["cast"]["step_down"][0],
                 "step_up": state["cast"]["step_up"] or "none",
                 "implementer": state["cast"]["implementer"] or "none"}, "legs": legs, "pieces": pieces,
        "totals": {"diff_stat": facts.get("diff_stat"), "files": facts.get("files"),
                   "spills": state["spills"], "stale": [s for j in judgment for s in j["stale"]],
                   "dead_ends": [s for j in judgment for s in j["dead_ends"]], "flags": state["flags"]},
        "judgment": judgment, "prescreen": state["prescreen"], "clean": state.get("clean", False),
        "audit": {"verdict": state["audit"]["verdict"], "confidence": state["audit"].get("confidence"),
                  "work_order_items": state["audit"].get("work_order_items", 0), "socket": state["audit"].get("socket")},
        "exit": {"reason": outcome["reason"], "detail": outcome["detail"]}, "series_result": state.get("series_result"),
        "check_due": check_stops, "reopen_orders": evidence_rows("reopen_orders"),
        "ordered_hand_ups": evidence_rows("ordered_hand_ups"),
        "acceptance_recordings": evidence_rows("acceptance_recordings"),
        "pending_hand_up": state["pending"], "unstarted_step_ups": state.get("unstarted_step_ups", []),
        "then": state["options"].get("then") or ""}}
    if state.get("piece_check") or state.get("piece_checks"):
        import relay_piece_checks
        payload["series_report"]["piece_checks"] = relay_piece_checks.piece_check_rows(state)
    return payload


# @beacon[
#   id=oc-relay@write_report,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Publishes the series report from committed relay facts: formats 2 and 3 delegate to publish_compact_report, while format 1 scans live series children by title substring and reads notes to recover an identical prior capture.,
# ]
def write_report(store: RelayRun, runtime: Runtime, outcome: dict) -> str:
    """Publish the gate and audit record, recovering an identical prior capture."""
    state = store.read()
    payload = report_payload(state, outcome)
    title = f"📊 Series report · S{state['n']} · {outcome['reason']}"
    if record_format_of(state) in (2, 3):
        return publish_compact_report(store, runtime, state, outcome, payload, title)
    note = "```yaml\n" + yaml.safe_dump(payload, sort_keys=False, allow_unicode=True) + "```\n"
    # Recover a capture acknowledged just before an owner died, without editing any node.
    for child in runtime.children(state["series"]):
        if title in child["name"]:
            _, existing = runtime.read(child["uuid"])
            if existing.strip() == note.strip():
                return child["uuid"]
    return runtime.capture(state["series"], title, note, record_kind="report")


def evaluation_pointers(leg: dict) -> list:
    """Every evaluation of one leg as a pointer to its canonical body.

    A compact evaluation points at its evidence item with its written,
    abandoned and credited disposition; a legacy evaluation stays at its
    original leg handle plus evaluation number.
    """
    rows = []
    for evaluation in leg.get("evaluations", []):
        receipt = evaluation.get("evidence") or {}
        row = {"evaluation": evaluation.get("number"),
               "written": bool(evaluation.get("written")),
               "abandoned": bool(evaluation.get("abandoned")),
               "credited": bool(evaluation.get("credited"))}
        if receipt.get("handle"):
            row["evidence"] = (copy.deepcopy(receipt) if receipt.get("file") else
                               {"handle": receipt["handle"], "section": "facts", "key": receipt.get("key")})
        else:
            row.update(socket=leg["socket"],
                       note="Legacy evaluation: read the leg's own facts fence by evaluation number")
        rows.append(row)
    return rows


def evaluation_data_reference(leg: dict, evaluation: dict, check: dict) -> dict | None:
    """Point at one evaluation's canonical check value without repeating its payload."""
    receipt = evaluation.get("evidence") or {}
    facts = evaluation.get("facts") or {}
    ident = check.get("id")
    if receipt.get("file"):
        if ident == "C8":
            path = ["facts", "claims"]
        elif ident == "C10":
            path = ["facts", "git", "value", "integrity"]
        else:
            index = next((i for i, row in enumerate(facts.get("checks") or []) if row.get("id") == ident), None)
            if index is None:
                return None
            path = ["facts", "checks", index, "data"]
        try:
            return file_records.file_locator(receipt["handle"], ident, receipt, {"facts": facts}, path)
        except (KeyError, TypeError):
            return None
    section = ("facts.claims" if ident == "C8" else
               "facts.git.value.integrity" if ident == "C10" else "facts.checks")
    if receipt.get("handle"):
        return {"handle": receipt["handle"], "section": section, "key": ident}
    if leg.get("socket"):
        return {"handle": leg["socket"], "section": "facts.checks",
                "key": {"evaluation": evaluation.get("number"), "check": ident}}
    return None


def report_check_refs(detail: dict, state: dict | None = None) -> dict:
    """Reference canonical evaluation bodies, including flag copies; stored format 2 is unchanged.

    A historical flag did not record its evaluation number. If identical data
    matches several retained observations, list those exact references rather
    than inventing which observation supplied the flag.
    """
    for index, row in enumerate(detail["series_report"]["legs"]):
        leg = state["legs"][index] if state is not None else {}
        evaluations = leg.get("evaluations") or []
        for check in row.get("checks") or []:
            if check.get("data") is None:
                continue
            if state is None:
                if check.get("id") in ("C8", "C10"):
                    check["data"] = {"ref": "facts.claims" if check["id"] == "C8" else "facts.git.value.integrity"}
                continue
            expected = file_records.canonical_json(check["data"])
            for evaluation in reversed(evaluations):
                matching = next((item for item in (evaluation.get("result") or {}).get("checks") or []
                                 if item.get("id") == check.get("id")
                                 and file_records.canonical_json(item.get("data")) == expected), None)
                if matching is not None:
                    reference = evaluation_data_reference(leg, evaluation, matching)
                    if reference is not None:
                        check["data"] = {"ref": reference}
                    break
    if state is not None:
        for flag in detail["series_report"]["totals"].get("flags") or []:
            if flag.get("data") is None:
                continue
            expected = file_records.canonical_json(flag["data"])
            references = []
            for leg in state["legs"]:
                if leg["leg"] != flag.get("leg") or (flag.get("series") and
                        flag["series"] != leg.get("source_series", state["series"])):
                    continue
                for evaluation in leg.get("evaluations") or []:
                    for check in (evaluation.get("result") or {}).get("checks") or []:
                        if (check.get("id") == flag.get("id")
                                and file_records.canonical_json(check.get("data")) == expected):
                            reference = evaluation_data_reference(leg, evaluation, check)
                            if reference is not None and reference not in references:
                                references.append(reference)
            if references:
                flag["data"] = ({"ref": references[0]} if len(references) == 1 else
                                {"refs": references,
                                 "identity": "Matching retained evaluations; the source flag omitted its evaluation number"})
    return detail


def report_collection(rows: list, evidence: str, artifact: dict, payload: dict, path: list,
                       key, *, include=None, status_field="status") -> dict:
    """Counts and exact locators for a whole row set, plus every selected actionable row."""
    counts = {}
    selected = []
    for index, row in enumerate(rows):
        status = str(row.get(status_field) or "unspecified") if isinstance(row, dict) else "unspecified"
        counts[status] = counts.get(status, 0) + 1
        if include is not None and include(row):
            selected.append({**row, "evidence": file_records.file_locator(
                evidence, key, artifact, payload, path + [index])})
    return {"count": len(rows), "counts": counts, "items": selected,
            "evidence": file_records.file_locator(evidence, key, artifact, payload, path)}


def compact_report_summary(state: dict, outcome: dict, detail: dict, detail_handle: str, detail_key: str, *,
                            artifact=None, payload=None) -> dict:
    """The decision-first compact series report, in the contract's fixed order.

    exit, audit, clean, then, series_result; held checks and causes with the
    reopen, hand-up and acceptance rows, the pieces table, judgment lines and
    totals; series/cast metadata and the pre-screen blind/open pointers; the
    retained piece-check rows, with their exact recorded fields and handles,
    when the state carries them; then one logical leg row per source-series
    leg, with socket, seat/session, landing/credit, head, confidence/flag,
    measured token/test totals, reached-check statuses and evaluation
    locators — every evaluation of the leg, not only the latest. A leg row
    never carries full check data, command output, refresh bodies or complete
    test inventories: those stay in the backing detail and the canonical
    evidence. Format 3 keeps complete histories in the file, with status counts,
    actionable rows and exact collection locators in this Workflowy report.
    """
    report = detail["series_report"]
    legs = []
    for leg, row in zip(state["legs"], report["legs"]):
        compact = {"leg": row["leg"], "socket": row["socket"], "session": row["session"],
                   "agent": row["agent"], "role": row["role"], "landing": row["landing"],
                   "pieces_done": row["pieces_done"], "credited": row["credited"],
                   "confidence": row["confidence"], "flag": row["flag"], "head": row["head"],
                   "calls": row["calls"], "tokens": row["tokens"], "tests": row["tests"],
                   "checks": [{"id": check.get("id"), "status": check.get("status"),
                               "reason": check.get("reason", "")} for check in row.get("checks") or []],
                   "evaluations": evaluation_pointers(leg)}
        if row.get("series"):
            compact["series"] = row["series"]
        legs.append(compact)
    prescreen = {"blind": report["prescreen"]}
    if (state.get("prescreen_run") or {}).get("open_handle"):
        prescreen["open"] = state["prescreen_run"]["open_handle"]
    audit = dict(report["audit"])
    if state["audit"].get("covered_by"):
        audit["covered_by"] = state["audit"]["covered_by"]
    fields = {"exit": report["exit"], "audit": audit, "clean": report["clean"],
              "then": report["then"], "series_result": report["series_result"],
              "check_due": report["check_due"], "reopen_orders": report["reopen_orders"],
              "ordered_hand_ups": report["ordered_hand_ups"],
              "acceptance_recordings": report["acceptance_recordings"],
              "pending_hand_up": report["pending_hand_up"], "unstarted_step_ups": report["unstarted_step_ups"],
              "pieces": report["pieces"],
              "judgment": report["judgment"], "totals": report["totals"],
              "series": report["series"], "cast": report["cast"], "prescreen": prescreen,
              "report": {"handle": detail_handle, "key": detail_key}}
    if "piece_checks" in report:
        fields["piece_checks"] = report["piece_checks"]
    fields["legs"] = legs
    if artifact is not None:
        base_path = ["series_report"]
        for index, row in enumerate(legs):
            checks = report["legs"][index].get("checks") or []
            # Keep meaningful statuses and held explanations, never check data.
            projected = [{key: check.get(key) for key in ("id", "status", "reason", "detail")}
                         for check in checks]
            collection = report_collection(
                projected, detail_handle, artifact, payload, base_path + ["legs", index, "checks"], detail_key,
                include=lambda check: check.get("status") not in ("pass", "n/a"))
            # Row locators hash the complete original check, not this projection.
            for item in collection["items"]:
                position = next(i for i, check in enumerate(checks) if check.get("id") == item["id"])
                item["evidence"] = file_records.file_locator(
                    detail_handle, item["id"], artifact, payload, base_path + ["legs", index, "checks", position])
            row["checks"] = collection
        for field in ("reopen_orders", "ordered_hand_ups", "acceptance_recordings"):
            fields[field] = report_collection(
                report[field], detail_handle, artifact, payload, base_path + [field], detail_key,
                include=(lambda row: row.get("piece") in state["pending"]) if field == "ordered_hand_ups" else None)
        totals = dict(fields["totals"])
        files = totals.get("files")
        totals["files"] = ({"count": len(files), "evidence": file_records.file_locator(
            detail_handle, detail_key, artifact, payload, base_path + ["totals", "files"])}
                          if isinstance(files, list) else files)
        totals["diff_stat"] = diff_stat_total(totals.get("diff_stat"))
        flags = report["totals"].get("flags") or []
        reported = {(row.get("leg"), check.get("id"), check.get("status"))
                    for row in report["legs"] for check in row.get("checks") or []
                    if check.get("status") not in ("pass", "n/a")}
        flag_report = report_collection(
            flags, detail_handle, artifact, payload, base_path + ["totals", "flags"], detail_key,
            include=lambda row: (row.get("leg"), row.get("id"), row.get("status")) not in reported)
        # Flag data can be a complete integrity inventory. Its meaningful cause
        # is already on the leg's check row; keep one report, not that inventory.
        flag_report["items"] = [{key: value for key, value in row.items() if key != "data"}
                                 for row in flag_report["items"]]
        totals["flags"] = flag_report
        fields["totals"] = totals
        if "piece_checks" in report:
            unresolved = report["piece_checks"].get("unresolved") or []
            keys = {(row.get("series"), row.get("piece"), row.get("check")) for row in unresolved}
            fields["piece_checks"] = {
                name: report_collection(
                    rows, detail_handle, artifact, payload, base_path + ["piece_checks", name], detail_key,
                    include=(lambda row: True) if name == "unresolved" else
                            (lambda row: (row.get("series"), row.get("piece"), row.get("check")) in keys))
                for name, rows in report["piece_checks"].items()
            }
        fields["report"] = file_records.file_locator(
            detail_handle, detail_key, artifact, payload, ["series_report"])
    return {"series_report": fields}


# @beacon[
#   id=oc-relay@publish_compact_report,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Stages format-3 report detail JSON and publishes its evidence item before capturing the summary; recovers lost summary captures by scanning live series children by title substring and reading notes for exact-body or report-key comparison.,
# ]
def publish_compact_report(store: RelayRun, runtime: Runtime, state: dict, outcome: dict,
                           payload: dict, title: str) -> str:
    """Publish complete backing detail before its decision-first summary, in the pinned format.

    The detail's identity key is the SHA-256 of the retained semantic payload
    as canonical JSON, before any publication handle, so an identical report —
    interim, deferred or final — is adopted by key and exact staged body after
    a lost acknowledgement, and genuinely different payloads are distinct
    immutable publications. No test or command is re-run to construct a
    report; the detail's big check bodies refer to the canonical evaluations.
    The detail and summary serialize without anchors or aliases, like every
    record body. Format 3 stages a canonical report file, captures a small entry
    point and summarizes histories with exact file locators; format 2 is unchanged.
    """
    fmt = record_format_of(state)
    projected = lumped_projection(state)
    detail = report_check_refs(copy.deepcopy(payload), projected if fmt == 3 else None)
    digest = hashlib.sha256(json.dumps(detail, sort_keys=True, separators=(",", ":"))
                            .encode("utf-8")).hexdigest()
    key = f"report/{series_core(state['series'])}/{digest}"
    home = ensure_evidence_home(store, runtime)
    record = {"record_format": fmt, "kind": "report", "series": state["series"], "key": key}
    artifact, file_payload = None, None
    if fmt == 3:
        file_payload = {"relay_record": record, **detail}
        artifact = stage_record_artifact(store, state, f"evidence/report/{digest}.json", file_payload)
    body = (artifact_entry_note(state, record, artifact, file_payload) if artifact is not None else
            fenced_note({"relay_record": record}) + "```yaml\n" + record_yaml(detail) + "```\n")
    detail_handle = publish_evidence_item(runtime, home, f"🧾 Report evidence · S{state['n']}",
                                          record, body)
    store.writer.update_series(
        store.series, report_key=key, report_detail_ap=detail_handle,
        report_artifact_path=artifact["file"] if artifact else None,
        report_artifact_sha256=artifact["sha256"] if artifact else None)
    summary = compact_report_summary(projected, outcome, detail, detail_handle, key,
                                     artifact=artifact, payload=file_payload)
    note = "```yaml\n" + record_yaml(summary) + "```\n"
    # Recover a capture acknowledged just before an owner died, without editing any node.
    for child in runtime.children(state["series"]):
        if title in child["name"]:
            _, existing = runtime.read(child["uuid"])
            if existing.strip() == note.strip():
                return child["uuid"]
            if fmt == 3:
                prior = relay_identity(existing, "series_report") or {}
                if (prior.get("report") or {}).get("key") == key:
                    raise RuntimeError(f"Summary publication conflict: {key} has a different body")
    return runtime.capture(state["series"], title, note, record_kind="report")


# @beacon[
#   id=oc-relay@evaluation_check_selection,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Projects one evaluation's check rows and issues for a piece checker across all three record formats: format 3 reads disk JSON via read_locator, format 2 reads the live Workflowy evidence note and parses facts YAML, and format 1 returns legacy.,
# ]
def evaluation_check_selection(runtime: Runtime, state: dict, leg: dict, number: int) -> dict:
    """The checker-facing selection of one evaluation, preserving stored-format readers.

    Carries that evaluation's exact summary check rows and red or unknown issue
    rows, with base, head and their evidence locators — never the raw claims
    body, inventories or full facts payload. U2's packet builder owns the
    selection; this is the projection it consumes, not a second selector. A
    legacy evaluation without an evidence receipt answers with its leg handle
    and evaluation number for U2's old-page window procedure.
    """
    evaluation = next((item for item in leg.get("evaluations", []) if item.get("number") == number), None)
    if evaluation is None:
        raise FormError(f"Leg {leg['leg']} has no evaluation {number}")
    locator = evaluation.get("evidence") or {}
    receipt = locator.get("handle")
    if not receipt:
        return {"evaluation": number, "leg": leg["leg"], "socket": leg["socket"], "status": "legacy"}
    if locator.get("file"):
        raw, problem = file_records.read_locator(locator)
        if problem:
            return {"evaluation": number, "leg": leg["leg"], "socket": leg["socket"],
                    "status": "unknown", "detail": problem, "evidence": locator}
        facts = json.loads(raw)
        body = {"facts": facts}
        summary = compact_leg_summary(facts, evaluation.get("result") or {}, receipt,
                                      artifact=locator, payload=body)
        git = (facts.get("git") or {}).get("value") or {}
        return {"evaluation": number, "leg": leg["leg"], "socket": leg["socket"],
                "base": git.get("base"), "head": git.get("head"),
                "checks": summary["checks"], "issues": summary["issues"], "done_when": summary["done_when"]}
    _, note = runtime.read(receipt)
    facts = yaml_form(note, "facts")[0]["facts"]
    checks = [{"id": check.get("id"), "status": check.get("status"), "reason": check.get("reason", ""),
               "evidence": {"handle": receipt, "section": "facts.checks", "key": check.get("id")}}
              for check in facts.get("checks") or []]
    counts, issues = done_when_summary(facts, evaluation.get("result") or {}, receipt)
    git = (facts.get("git") or {}).get("value") or {}
    return {"evaluation": number, "leg": leg["leg"], "socket": leg["socket"],
            "base": git.get("base"), "head": git.get("head"),
            "checks": checks, "issues": issues, "done_when": counts}


def finish(store: RelayRun, runtime: Runtime, reason: str, detail: str = "", code: int = 3,
           *, landing_stop: str | None = None) -> int:
    outcome = {"code": code, "reason": reason, "detail": detail}
    if landing_stop:
        outcome["landing_stop"] = landing_stop
    state = store.read()
    pinned = state.get("prescreen_run") or {}
    facts = git_facts(state["options"]["worktree"], pinned.get("base") or state["base"], head=pinned.get("head"))
    store.writer.update_series(
        store.series, series_git_diff_stat=(facts.value or {}).get("diff_stat"),
        series_git_files=(facts.value or {}).get("files"), clean=bool(state["clean"] and code != 3 and facts.status != "unknown"))
    if facts.status == "unknown":
        record_flag(store, {"id": "git", "status": "unknown", "detail": facts.detail})
    if code == 3 and state.get("outcome") != outcome:
        store.writer.append_series_order(store.series, order_kind="stop", code=code, reason=reason,
                                          detail=detail, landing_stop=landing_stop)
    terminal_state = ("series_done" if code == 0 else "cancelled" if reason == "cancelled"
                      else "step_up_wait" if reason == "step_up_wait" else "held" if landing_stop == "held" else "stopped")
    if state.get("outcome") != outcome:
        store.writer.finish_series(store.series, state=terminal_state, outcome_code=code,
                                   outcome_reason=reason, outcome_detail=detail, outcome_landing_stop=landing_stop)
    try:
        handle = write_report(store, runtime, outcome)
        complete_report_links(store, runtime, handle)
        store.writer.update_series(store.series, report_ap=handle, report_error=None)
    except Exception as exc:
        # Preserve the intended exit, and the write failure, for a later re-attach.
        store.writer.update_series(store.series, report_error=f"Series report capture failed: {exc}")
    print_report_head(store.read())
    return code


AUDIT_TOKENS = ("‹relay:base›", "‹relay:head›", "‹relay:prescreen›")


def record_flag(store, flag):
    """One typed journal entry; report mirrors never become another authority."""
    if flag not in store.read()["flags"]:
        store.writer.append_series_order(
            store.series, order_kind="flag", flag_id=flag["id"], leg_num=flag.get("leg"),
            status=flag["status"], reason=flag.get("reason"), detail=flag.get("detail", ""),
            data=measurement_summary(flag.get("data")), step_up=flag.get("step_up"))
    store.writer.update_series(store.series, clean=False)


def save_audit_progress(store, progress):
    """Persist the split audit's named slot and first-input transitions, never its prose verdict."""
    values = {"audit_complete": bool(progress.get("complete")),
              "audit_partial_role": progress.get("partial"), "audit_slots_filled": bool(progress.get("slots_filled"))}
    for role, slot in (progress.get("slots") or {}).items():
        values[f"audit_{role}_slot_after"] = slot["after"]
        values[f"audit_{role}_slot_done"] = slot["done"]
    store.writer.update_series_audit(store.series, **values)
    state = store.read()
    for role in ("finder", "adjudicator"):
        if role not in progress:
            continue
        run = progress[role]
        audit_id = run.get("id") or role
        if role not in state["audit_progress"]:
            store.writer.open_audit(store.series, audit_id=audit_id, role=role,
                                    socket_ap=state["audit_sockets"][role],
                                    started_at=epoch(run.get("start")) or time.time())
        first, last = run.get("first_input") or {}, run.get("last_wait") or {}
        store.writer.update_audit_slot(
            store.series, audit_id, slot_phase=run["phase"], slot_filled=bool(progress.get("slots_filled")),
            session_id=run.get("session"),
            agent=run.get("agent"), unknown_since=run.get("unknown_since"),
            last_wait_code=last.get("code"), last_wait_text=last.get("text"),
            first_input_session=first.get("session"),
            first_input_answer=encode_first_input_answer(first.get("answer")),
            first_input_witness=first.get("witness"), first_input_retained=first.get("retained"),
            first_input_at=epoch(first.get("at")), detail=run.get("detail"), finished_at=epoch(run.get("end")))


def fill_audit_slots(store: RelayRun, runtime: Runtime) -> int | None:
    state = store.read()
    progress = state["audit_progress"]
    if progress.get("slots_filled"):
        return None
    def read_note(handle):
        try:
            return runtime.read(handle)[1]
        except Exception as exc:
            record_flag(store, {"id": "audit_slots", "status": "unknown",
                                "detail": f"The audit slot note could not be read: {exc}"})
            raise
    replacements = dict(zip(AUDIT_TOKENS, (state["prescreen_run"]["base"] or "unknown",
                                         state["prescreen_run"]["head"] or "unknown", state["prescreen"])))
    if not progress.get("slots"):
        slots = {}
        # Read both before replacing anything; a missing token starts no auditor.
        for role in ("finder", "adjudicator"):
            handle = state["audit_sockets"][role]
            note = read_note(handle)
            if not all(token in note for token in AUDIT_TOKENS):
                return finish(store, runtime, "check_failed: audit_slots", f"The {role} socket is missing an audit slot token")
            after = note
            for token, value in replacements.items():
                after = after.replace(token, value)
            slots[role] = {"handle": handle, "after": after, "done": False}
        progress["slots"] = slots
        save_audit_progress(store, progress)
    for role, slot in progress["slots"].items():
        if slot["done"]:
            continue
        live = read_note(slot["handle"])
        if live != slot["after"]:
            if not all(token in live for token in AUDIT_TOKENS):
                return finish(store, runtime, "check_failed: audit_slots", f"The {role} socket is missing an audit slot token")
            # The daemon changes only these exact strings, preserving all other
            # live text even if the author edited it since our first read.
            try:
                matched = runtime.replace_slots(slot["handle"], replacements)
            except Exception as exc:
                record_flag(store, {"id": "audit_slots", "status": "unknown",
                                    "detail": f"The audit token edit acknowledgement could not be read: {exc}"})
                raise
            if matched is False:
                return finish(store, runtime, "check_failed: audit_slots", f"The {role} socket lost an audit slot token")
        slot["done"] = True
        save_audit_progress(store, progress)
    progress["slots_filled"] = True
    save_audit_progress(store, progress)
    return None


# @beacon[
#   id=oc-relay@wait_auditor,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Starts and polls one split-audit seat (finder or adjudicator) in 5 s wait_leg loops with unknown_minutes tracking, adopting found sessions only via classify_found_start and reading the live audit socket before appending structured submission instructions.,
# ]
def wait_auditor(store: RelayRun, runtime: Runtime, role: str) -> int | None:
    """The existing start and wait adapters, with row W only and no new deadline; a session found for a starting
    or refused run is finished and adopted only through the first-input owner (classify_found_start), else
    retained with one crashed stop, and a start that fails after its session existed is that session's recovery,
    not a fresh start."""
    import oc_backend
    while True:
        state = store.read()
        progress = state["audit_progress"]
        run = progress.setdefault(role, {"phase": "prepared", "session": None})
        if run["phase"] == "done":
            return None
        if not run["session"] and run["phase"] in ("starting", "refused"):
            found = runtime.find_session(state["audit_sockets"][role])
            if found.status == "unknown":
                mapped = wait_mapping(5, text=found.detail, now=time.time(), unknown_since=run.get("unknown_since"),
                                      unknown_minutes=state["options"]["unknown_minutes"])
                run["unknown_since"] = (mapped.data or {}).get("unknown_since", run.get("unknown_since"))
                save_audit_progress(store, progress)
                if mapped.status == "stop":
                    return finish(store, runtime, mapped.reason, mapped.detail)
                time.sleep(1)
                continue
            if found.value:
                verdict = classify_found_start(runtime, found.value)
                run["first_input"] = {"session": found.value, "answer": verdict["answer"],
                                      "witness": verdict["witness"], "retained": not verdict["adopt"],
                                      "at": utc_now()}
                if verdict["adopt"]:
                    run["session"] = found.value
                else:
                    run["phase"] = "starting"
                    save_audit_progress(store, progress)
                    return finish(store, runtime, "crashed",
                                  first_input_stop_detail(found.value, state["audit_sockets"][role], role,
                                                          run.get("agent"), verdict["answer"],
                                                          verdict["witness"]))
            else:
                run["session"] = None
                run["phase"] = "prepared"
        if not run["session"]:
            # Read the cast at this start's intent, just as the leg owner does.
            state = store.read()
            if state["cancel_requested"]:
                return finish(store, runtime, "cancelled", "No further auditor was started")
            try:
                store.writer.update_series(store.series, state="auditing", expected_version=state["revision"])
            except RelayConflict:
                continue
            run.update(phase="starting", agent=state["cast"][role], start=utc_now())
            save_audit_progress(store, progress)
            instruction = (f"\n## Relay structured return\n\nSubmit completion through the launcher, not a title or "
                           f"parseable prose line. Audit id: {run.get('id') or role}.\n"
                           f"bash {stable_entry('scripts/oc.sh', origin=__file__)} relay audit "
                           + (f"finder-complete --series \"{store.series}\" --audit-id {run.get('id') or role} --json"
                              if role == "finder" else
                              f"verdict --series \"{store.series}\" --audit-id {run.get('id') or role} "
                              "--verdict GO --confidence high "
                              "[--work-order-json /absolute/file.json] --json") + "\n"
                           "Use the actual verdict (GO, AMEND or NO-GO), confidence and typed Work Order items.\n")
            _, live = runtime.read(state["audit_sockets"][role])
            if instruction not in live:
                runtime.append(state["audit_sockets"][role], instruction)
            try:
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    run["session"] = runtime.start_leg(run["agent"], state["audit_sockets"][role], state["program"], role)
            except (SystemExit, oc_backend.SeatError) as exc:
                run["detail"] = output.getvalue() + str(exc)
                # A failure after its session existed is that session's recovery, never a fresh start: find the
                # session, finish its recorded first message through the owner, and adopt or retain. An unknown
                # outcome observes in place under the existing bound; a readable empty socket after a definite
                # refusal is the pre-creation refusal it always was.
                adopted = False
                while True:
                    found = runtime.find_session(state["audit_sockets"][role])
                    empty = found.status != "unknown" and not found.value
                    unknown = found.status == "unknown" or (isinstance(exc, oc_backend.SeatError)
                                                            and exc.exit_code == oc_backend.EXIT_UNKNOWN and empty)
                    if unknown:
                        mapped = wait_mapping(5, text=run["detail"], now=time.time(),
                                              unknown_since=run.get("unknown_since"),
                                              unknown_minutes=state["options"]["unknown_minutes"])
                        run["unknown_since"] = (mapped.data or {}).get("unknown_since", run.get("unknown_since"))
                        save_audit_progress(store, progress)
                        if mapped.status == "stop":
                            return finish(store, runtime, mapped.reason, mapped.detail)
                        time.sleep(1)
                        continue
                    if empty:
                        break                            # proved pre-creation refusal: the refused path below
                    verdict = classify_found_start(runtime, found.value)
                    run["first_input"] = {"session": found.value, "answer": verdict["answer"],
                                          "witness": verdict["witness"], "retained": not verdict["adopt"],
                                          "at": utc_now()}
                    if verdict["adopt"]:
                        run["session"] = found.value     # the lines after the try persist and wait, as today
                        adopted = True
                        break
                    run["phase"] = "starting"
                    save_audit_progress(store, progress)
                    return finish(store, runtime, "crashed",
                                  first_input_stop_detail(found.value, state["audit_sockets"][role], role,
                                                          run.get("agent"), verdict["answer"],
                                                          verdict["witness"]))
                if not adopted:
                    run["phase"] = "refused"
                    save_audit_progress(store, progress)
                    return finish(store, runtime, "start_refused", run["detail"])
            run["phase"] = "running"
            save_audit_progress(store, progress)
        code, text = runtime.wait_leg(run["session"])
        mapped = wait_mapping(code, text=text, now=time.time(), unknown_since=run.get("unknown_since"),
                              unknown_minutes=state["options"]["unknown_minutes"])
        run["unknown_since"] = (mapped.data or {}).get("unknown_since") if code == 5 else None
        run["last_wait"] = {"code": code, "text": text, "check": mapped.record()}
        if code == 0:
            run.update(phase="done", end=utc_now())
        save_audit_progress(store, progress)
        if mapped.status == "stop":
            return finish(store, runtime, mapped.reason, mapped.detail)
        if code == 0:
            return None


# @beacon[
#   id=oc-relay@run_audit_pair,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Reads and edits audit socket slot tokens via fill_audit_slots, polls finder and adjudicator via wait_auditor, and commits audit status from structured relay_audits rows; missing submissions stop as audit_partial without title or prose fallback.,
# ]
def run_audit_pair(store: RelayRun, runtime: Runtime) -> int | None:
    """Continue each recorded stage; incomplete or unreadable findings never advance."""
    if (terminal := fill_audit_slots(store, runtime)) is not None:
        return terminal
    if (terminal := wait_auditor(store, runtime, "finder")) is not None:
        return terminal
    state = store.read()
    if state["audit_progress"].get("finder", {}).get("finder_state") != "complete":
        store.writer.update_series_audit(store.series, audit_partial_role="finder")
        return finish(store, runtime, "check_failed: audit_partial", "The finder has not committed finder-complete")
    if (terminal := wait_auditor(store, runtime, "adjudicator")) is not None:
        return terminal
    state = store.read()
    verdict = state["audit_progress"].get("adjudicator") or {}
    if not verdict.get("verdict"):
        store.writer.update_series_audit(store.series, audit_partial_role="adjudicator")
        return finish(store, runtime, "check_failed: audit_partial", "No committed audit verdict is present")
    store.writer.update_series_audit(
        store.series, audit_status=verdict["verdict"], audit_confidence=verdict["confidence"],
        audit_verdict_socket_ap=verdict.get("verdict_ap") or state["audit_sockets"]["adjudicator"],
        audit_work_order_count=len(verdict["work_order_items"]), audit_complete=True, audit_partial_role=None)
    return None


def contains_unknown(value) -> bool:
    if isinstance(value, dict):
        return value.get("status") == "unknown" or any(contains_unknown(item) for item in value.values())
    return isinstance(value, list) and any(contains_unknown(item) for item in value)


def series_clean(state: dict, screen: dict) -> bool:
    if state.get("stops") or state["flags"] or (state.get("closing") or {}).get("code") == 3:
        return False
    if any((leg.get("addendum") or {}).get("confidence") == "low" for leg in state["legs"]):
        return False
    return not contains_unknown(screen) and all(item.get("result") == "green" for item in
        screen["sections"]["done_when_trace"]["items"] if item["kind"] in ("test", "check"))


# @beacon[
#   id=oc-relay@complete_report_links,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Updates deferred and lumped audit coverage columns in SQLite and reads the live earlier deferred report note before appending one exact Superseded by line.,
# ]
def complete_report_links(store: RelayRun, runtime: Runtime, report: str) -> None:
    """The only edits to prior evidence are the contract's two completion writes."""
    state = store.read()
    deferred = state.get("deferred_audit")
    if deferred and not deferred.get("superseded_by") and state["audit"]["verdict"] in ("GO", "AMEND", "NO-GO"):
        earlier = deferred["report"]
        line = f"Superseded by {report}"
        _, note = runtime.read(earlier)
        if line not in note.splitlines():
            runtime.append(earlier, line)
        store.writer.update_series_audit(store.series, audit_superseded_by_ap=report)
    if state["options"].get("lump_with") and state["audit"]["verdict"] in ("GO", "AMEND", "NO-GO"):
        prior = state["options"]["lump_with"]
        store.writer.update_series_audit(
            prior, audit_status=state["audit"]["verdict"], audit_confidence=state["audit"].get("confidence"),
            audit_verdict_socket_ap=state["audit"].get("socket"),
            audit_work_order_count=state["audit"].get("work_order_items"),
            audit_covered_by_series_ap=state["series"], audit_covered_by_report_ap=report)


def interim_report(store: RelayRun, runtime: Runtime) -> None:
    state = store.read()
    if not state.get("interim_return"):
        store.writer.update_series_audit(store.series, audit_status="running")
        store.writer.update_series(store.series, state="audit_running")
        store.writer.set_interim_return(store.series, reason="audit_running")
    state = store.read()
    if not state["interim_return"]["report"]:
        handle = write_report(store, runtime, state["interim_return"]["outcome"])
        store.writer.set_interim_return(store.series, reason="audit_running", report_ap=handle,
                                        consumed=state["interim_return"]["consumed"])


# @beacon[
#   id=oc-relay@close_series,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Continues the existing close using typed pending-run and audit columns, immutable pre-screen artifacts, clean deferral and CAS-consumed interim returns; no state-file journal remains.,
# ]
def close_series(store: RelayRun, runtime: Runtime, *, reason="series_done", detail="The series reached its end", code=0) -> int:
    state = store.read()
    if not state.get("closing"):
        store.writer.begin_close(store.series, code=code, reason=reason, detail=detail)
    state = store.read()
    if not state.get("prescreen_run"):
        # A compact close journals its pending pre-screen run id before
        # constructing it, so a recovery reuses the staged run instead of
        # executing the trace again to repair a lost acknowledgement.
        run_id = None
        if record_format_of(state) in (2, 3):
            run_id = (state.get("prescreen_pending_run") or {}).get("run_id") or uuid.uuid4().hex[:12]
            store.writer.set_prescreen_pending(store.series, run_id=run_id)
            state = store.read()
        result = build_prescreen(state, runtime, records=report_records(state),
                                 base=report_records(state)[0]["base"], run_id=run_id)
        manifest = prescreen_manifest_path(state, run_id) if run_id else None
        store.writer.record_prescreen(
            store.series, prescreen_ap=result["handle"], open_handle=result.get("open_handle"),
            base_sha=result.get("base"), head_sha=result.get("head"),
            artifact_path=str(manifest) if manifest else None,
            artifact_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest() if manifest and manifest.exists() else None,
            summary=measurement_summary(result), clean=series_clean(store.read(), result))
    state = store.read()
    if (state["options"].get("lump") == "first" and state["clean"]
            and not state["options"].get("audit_deferred")):
        store.writer.update_series_audit(store.series, audit_status="deferred")
        closing = state["closing"]
        return finish(store, runtime, closing["reason"], closing["detail"], closing["code"])
    if (state["options"].get("overlap") and state["clean"] and state["options"].get("audit")
            and not state["audit_progress"].get("complete")):
        interim_report(store, runtime)
    if state["options"].get("audit") and not state["audit_progress"].get("complete"):
        if (terminal := run_audit_pair(store, runtime)) is not None:
            return terminal
    closing = store.read()["closing"]
    return finish(store, runtime, closing["reason"], closing["detail"], closing["code"])


def print_report_head(state: dict) -> None:
    outcome = state.get("outcome")
    if outcome:
        separator = "\n" if outcome.get("landing_stop") or outcome["reason"] == "cap_reached" else " "
        print(f"{outcome['reason']}:{separator}{outcome['detail']}", flush=True)
        print(f"Series report: {state.get('report') or 'unknown'} · series {state['series']}", flush=True)
        if covered := state.get("audit", {}).get("covered_by"):
            print(f"Audit covered by {covered['series']} · report {covered['report']}", flush=True)
        if state.get("report_error"):
            print(state["report_error"], flush=True)


def stored_standing(lines):
    return [{"line_id": sid, **item} for sid, item in lines.items()]


def acceptance_columns(item):
    """Translate the existing report-shaped recording to the typed acceptance writer."""
    landing = item.get("after_landing") or (None, None)
    paths = item.get("paths") or []
    return {"kind": item["kind"], "head_sha": item.get("head"), "ruling_ap": item.get("ruling"),
            "after_leg_num": landing[0], "after_evaluation_num": landing[1],
            "paths": [p["path"] for p in paths],
            "before": {p["path"]: {"sha256": p["old_sha256"]} for p in paths if p.get("old_sha256")},
            "after": {p["path"]: {"sha256": p["new_sha256"], "commit": item.get("head")}
                      for p in paths if p.get("new_sha256")}}


def measurement_summary(value):
    """Keep typed measurement metadata in SQLite; channel text and transcripts stay in immutable files."""
    if isinstance(value, list):
        return [measurement_summary(item) for item in value]
    if isinstance(value, dict):
        return {key: measurement_summary(item) for key, item in value.items()
                if key not in ("stdout", "stderr", "transcript", "tools", "source_diff", "diff")
                and not (key == "calls" and isinstance(item, list))}
    return value


def save_evaluation(store, leg, evaluation, *, completed=False):
    """Journal one typed evaluation; retain its complete measured body on disk before storing its hash."""
    if evaluation.get("evidence_error"):
        store.writer.upsert_evaluation(
            store.series, leg["leg"], evaluation["number"],
            status="abandoned" if evaluation.get("abandoned") else "completed" if completed else "pending",
            abandoned=bool(evaluation.get("abandoned")), credited=bool(evaluation.get("credited")))
        return
    facts = evaluation.get("gathered") or evaluation.get("facts") or {}
    git = evaluation.get("git") or facts.get("git") or {}
    ledger = evaluation.get("ledger") or facts.get("ledger") or {}
    receipts = facts.get("receipts") or {}
    result = evaluation.get("result") or {}
    totals = facts.get("totals") or {}
    pointer = evaluation.get("evidence") or {}
    artifact = None
    if evaluation.get("file_payload"):
        payload = evaluation["file_payload"]
        artifact = stage_record_artifact(
            store, store.read(), f"evidence/evaluation/leg-{leg['leg']}-evaluation-{evaluation['number']}.json", payload)
    elif facts or ledger.get("value") is not None:
        body = {"facts": facts, "ledger": ledger}
        digest = hashlib.sha256(file_records.canonical_json(body)).hexdigest()
        artifact = stage_record_artifact(
            store, store.read(), f"evidence/observations/leg-{leg['leg']}-evaluation-{evaluation['number']}-{digest}.json", body)
    git_value = git.get("value") or {}
    published = pointer if pointer.get("file") else {}
    store.writer.upsert_evaluation(
        store.series, leg["leg"], evaluation["number"],
        status="abandoned" if evaluation.get("abandoned") else "completed" if completed else "pending",
        running_command=evaluation.get("running_command"), checks=measurement_summary(evaluation.get("checks") or result.get("checks") or []),
        ledger_status=ledger.get("status"), ledger_detail=ledger.get("detail"),
        ledger_path=artifact["file"] if artifact else None, ledger_sha256=artifact["sha256"] if artifact else None,
        git_status=git.get("status"), git_detail=git.get("detail"), git_base_sha=git_value.get("base"),
        git_head_sha=git_value.get("head"), git_summary=(measurement_summary(
            {key: value for key, value in git_value.items() if key != "integrity"}) if git.get("value") is not None else None),
        git_integrity=measurement_summary(git_value.get("integrity")),
        receipts_status=receipts.get("status"), receipts_detail=receipts.get("detail"),
        facts_refreshed_at=facts.get("refreshed_at"), facts_sessions=facts.get("sessions"),
        facts_calls=totals.get("calls"), facts_tokens=totals.get("tokens"),
        facts_tests=measurement_summary(facts.get("tests")), facts_last_errors=facts.get("last_errors"),
        facts_claims=measurement_summary(facts.get("claims")), facts_done_when_items=facts.get("done_when_items"),
        result_action=result.get("action"), result_reason=result.get("reason"), result_detail=result.get("detail"),
        result_complete=bool(result.get("complete")), result_causes=measurement_summary(result.get("causes") or []),
        result_flags=measurement_summary(result.get("flags") or []), addendum=evaluation.get("addendum"),
        raw_addendum=evaluation.get("raw_addendum"), pub_key=pointer.get("key"),
        evidence_handle=pointer.get("handle"), evidence_file=published.get("file"),
        evidence_json_path=published.get("json_path"), evidence_bytes=published.get("bytes"),
        evidence_sha256=published.get("sha256"),
        summary_written=bool(evaluation.get("written")), credited=bool(evaluation.get("credited")),
        abandoned=bool(evaluation.get("abandoned")))


# @beacon[
#   id=oc-relay@save_leg,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Persists typed leg transitions and complete native first-input answers without overwriting submitted heads; textual failures retain unknown numeric exit codes, evidence stays on disk and head credit stays with its atomic writer.,
# ]
def save_leg(store: RelayRun, leg: dict, **fields) -> dict:
    """Persist a leg transition, not a mutable series snapshot or arbitrary callback."""
    wait = leg.get("last_wait") or {}
    stall = leg.get("stall") or {}
    first = leg.get("first_input") or {}
    back_state = leg.get("back") or {}
    git = leg.get("git") or {}
    facts = leg.get("facts") or {}
    totals = facts.get("totals") or {}
    kwargs = {"status": leg["phase"], "session_id": leg.get("session"), "own_sessions": leg.get("own_sessions") or [],
              "ended_at": epoch(leg.get("end")), "agent": leg.get("agent") or "",
              "agent_list": leg.get("agent_list") or [], "agent_index": leg.get("agent_index", 0),
              "start_error": leg.get("start_error"), "unknown_since": leg.get("unknown_since"),
              "last_wait_code": wait.get("code"), "last_wait_text": wait.get("text"),
              "stall_status": stall.get("status"), "stall_detail": stall.get("detail"), "stall_value": stall.get("value"),
              "first_input_session": first.get("session"),
              "first_input_answer": encode_first_input_answer(first.get("answer")),
              "first_input_witness": first.get("witness"), "first_input_retained": first.get("retained"),
              "first_input_at": epoch(first.get("at")), "back_check": back_state.get("check"),
              "back_reason": back_state.get("reason"), "back_message": back_state.get("message"),
              "back_phase": back_state.get("phase"), "back_scope": back_state.get("scope"),
              "back_counts": leg.get("back_counts") or {}, "landing_override": leg.get("landing"),
              "landing_stop": leg.get("landing_stop"), "raw_addendum": leg.get("raw_addendum"),
              "checks": measurement_summary(leg.get("checks") or []), "observation_flags": leg.get("observation_flags") or [],
              "switches": leg.get("switches") or [], "git_diff_stat": git.get("diff_stat"),
              "git_files": git.get("files"), "git_acceptance": git.get("acceptance"),
              "facts_refreshed_at": facts.get("refreshed_at"), "facts_sessions": facts.get("sessions"),
              "facts_calls": totals.get("calls"), "facts_tokens": totals.get("tokens"),
              "facts_tests": measurement_summary(facts.get("tests")), "facts_last_errors": facts.get("last_errors")}
    for key in ("credited", "has_series_result", "resumed_after", "destructive_ruling"):
        if key in leg:
            kwargs[key] = leg[key]
    if leg.get("start"):
        kwargs["started_at"] = epoch(leg["start"])
    store.writer.update_leg(store.series, leg["leg"], **kwargs)
    for number, attempt in enumerate(leg.get("attempts") or [], 1):
        if attempt.get("status") == "imported":
            continue
        store.writer.record_leg_attempt(
            store.series, leg["leg"], attempt_num=number, agent=attempt["agent"],
            session_id=attempt.get("session"), status=attempt.get("status", "running"),
            started_at=epoch(attempt.get("start")) or epoch(leg.get("start")),
            ended_at=epoch(attempt.get("end")), detail=attempt.get("detail") or attempt.get("start_error"),
            exit_code=int(attempt["exit_code"]) if isinstance(attempt.get("exit_code"), int) else None)
    pending = leg.get("evaluation_pending")
    for evaluation in (leg.get("evaluations") or [])[-1:]:
        if pending is None or pending["number"] != evaluation["number"]:
            # Its complete body and typed result were journaled before publication.
            # Finishing or abandoning it never restages raw evidence from a summary.
            store.writer.upsert_evaluation(
                store.series, leg["leg"], evaluation["number"],
                status="abandoned" if evaluation.get("abandoned") else "completed",
                credited=bool(evaluation.get("credited")), abandoned=bool(evaluation.get("abandoned")))
    if pending is not None:
        save_evaluation(store, leg, pending, completed=any(
            item["number"] == pending["number"] for item in leg.get("evaluations") or []))
    if "series_result" in fields:
        store.writer.update_series(store.series, series_result=fields["series_result"])
    return store.read()


def back_stop(store: RelayRun, runtime: Runtime, result: dict, detail: str) -> int:
    row = {**result["checks"][-1], "detail": detail}
    return finish(store, runtime, result["reason"], cause_lines([*result["causes"], row]), landing_stop="back")


# @beacon[
#   id=oc-relay@send_back,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Journals one same-seat BACK repair or stops on a repeated failure; paired observe_back reads the live leg socket before appending the BACK notice and polls via resume_leg (daemon thread + 5 s stall) or 5 s wait_back.,
# ]
def send_back(store: RelayRun, runtime: Runtime, leg: dict, result: dict) -> int | None:
    """Journal the same-seat repair once per row, without crediting its landing."""
    check = result["checks"][-1]["id"]
    counts = leg.setdefault("back_counts", {})
    if counts.get(check, 0):
        leg["landing_stop"] = "back"
        save_leg(store, leg)
        return back_stop(store, runtime, result, f"{check} failed again: {result['detail']}")
    counts[check] = 1
    message = back_message(check, result["detail"])
    leg["back"] = {"check": check, "reason": result["reason"], "message": message,
                   "phase": "prepared", "scope": None}
    leg["phase"] = "back"
    leg.pop("evaluation_pending", None)
    save_leg(store, leg)
    return None


def observe_back(store: RelayRun, runtime: Runtime, leg: dict, options: dict) -> tuple[dict, int | None]:
    request = leg["back"]
    if request["scope"] is not None:
        code, text = runtime.wait_back(leg["session"], request["scope"])
        return {"code": code, "text": text, "guard_refused": False}, None
    section = f"## Relay · BACK {request['check']}\n\n{request['message']}"
    _, note = runtime.read(leg["socket"])
    if section not in note:
        runtime.append(leg["socket"], section)
    def scope(value):
        request.update(scope=value, phase="waiting")
        save_leg(store, leg)
    def observation(value):
        if value.status == "unknown":
            flags = leg.setdefault("observation_flags", [])
            item = unavailable("W2", value).record()
            if item not in flags:
                flags.append(item)
            save_leg(store, leg)
    result = runtime.resume_leg(leg, request["message"], scope, observation, options["stall_minutes"])
    if result.get("stalled") is not None:
        return result, finish(store, runtime, "stalled", str(result["stalled"]))
    if result["guard_refused"]:
        leg["phase"], request["phase"] = "landed", "refused"
        leg["landing_stop"] = "back"
        save_leg(store, leg)
        return result, back_stop(store, runtime, leg["evaluation"], result["text"])
    return result, None


def leg_agents(cast: dict, role: str) -> list[str]:
    if role == "step-down implementer":
        return cast["step_down"]
    if role == "step-up implementer":
        return cast["step_up"]
    return [cast["implementer"]]


# @beacon[
#   id=oc-relay@start_with_fallback,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=CAS-orders start intent against cast and cancellation before journaling the leg's typed fallback attempt; existing sessions still require full first-input proof and prior attempts never prove a new start refused.,
# ]
def start_with_fallback(store: RelayRun, runtime: Runtime, leg: dict) -> int | None:
    """Step-down and step-up legs each try their own ordered list. A start that fails after its session existed
    is that session's recovery, not the next agent's start: the created session is finished and adopted through
    the first-input owner, retained with one crashed stop, or — while the outcome is unknown — observed in place
    under the existing bound. A session this leg recorded before the attempt (attempts or own_sessions) is
    effective absence for this attempt, filtered before the outcome is classified: absence proves only a
    definite refusal, never an unknown one."""
    import oc_backend
    while True:
        state = store.read()
        role = leg["header"]["role"]
        agents = leg_agents(state["cast"], role)
        if leg.get("agent_list") != agents:
            leg["agent_list"], leg["agent_index"] = agents, 0
        index = leg.get("agent_index", 0)
        if index >= len(agents):
            if role == "step-up implementer":
                defer_step_up(store, leg)
                return None
            save_leg(store, leg)
            return finish(store, runtime, "start_refused", leg.get("start_error", "The armed agent list is exhausted"))
        current = store.read()
        if current["cancel_requested"]:
            return finish(store, runtime, "cancelled", "No further leg was started")
        if leg_agents(current["cast"], role) != agents:
            continue
        try:
            store.writer.update_series(store.series, state="running", expected_version=current["revision"])
        except RelayConflict:
            continue
        leg.update(phase="starting", agent=agents[index], start=leg["start"] or utc_now())
        attempts = leg.setdefault("attempts", [])
        if attempts:
            previous = attempts[-1]
            leg.setdefault("switches", []).append({"from": previous["agent"], "to": agents[index],
                "reason": previous.get("status"), "detail": previous.get("detail", "")})
        attempts.append({"agent": agents[index], "session": None, "start": utc_now(), "status": "starting"})
        save_leg(store, leg)
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                leg["session"] = runtime.start_leg(leg["agent"], leg["socket"], state["program"], role)
        except (SystemExit, oc_backend.SeatError) as exc:
            leg["start_error"] = output.getvalue() + str(exc)
            exit_code = getattr(exc, "exit_code", getattr(exc, "code", None))
            # Keep the failure text and nothing else yet: a failure after its session existed is that session's
            # recovery, never a fresh start. A session this leg recorded before the attempt is not this
            # attempt's: effective absence for it, decided before the outcome is classified — absence keeps a
            # definite refusal a refusal, and keeps EXIT_UNKNOWN unknown (observed under the existing bound)
            # instead of reading as a refusal nobody knows happened.
            adopted = False
            while True:
                found = runtime.find_session(leg["socket"])
                prior = {s for s in (a.get("session") for a in leg.get("attempts", [])) if s} | set(
                    leg.get("own_sessions", []))
                absent = found.status != "unknown" and (not found.value or found.value in prior)
                unknown = found.status == "unknown" or (isinstance(exc, oc_backend.SeatError)
                                                        and exc.exit_code == oc_backend.EXIT_UNKNOWN and absent)
                if unknown:
                    mapped = wait_mapping(5, text=leg["start_error"], now=time.time(),
                                          unknown_since=leg.get("unknown_since"),
                                          unknown_minutes=state["options"]["unknown_minutes"])
                    leg["unknown_since"] = (mapped.data or {}).get("unknown_since", leg.get("unknown_since"))
                    leg["checks"] = [mapped.record()]
                    if mapped.status != "stop":
                        save_leg(store, leg)
                        time.sleep(1)
                        continue
                    leg["attempts"][-1].update(detail=leg["start_error"], exit_code=exit_code)
                    save_leg(store, leg)
                    return finish(store, runtime, mapped.reason, mapped.detail)
                if absent:
                    break                                # proved pre-creation refusal: the refused path below
                verdict = classify_found_start(runtime, found.value)
                if verdict["adopt"]:
                    leg["session"] = found.value         # the success path's assignments, run here instead
                    leg["first_input"] = {"session": found.value, "answer": verdict["answer"],
                                          "witness": verdict["witness"], "retained": False, "at": utc_now()}
                    leg["attempts"][-1].update(session=found.value, status="running",
                                               start_error=leg["start_error"])
                    leg.setdefault("own_sessions", []).append(found.value)
                    save_leg(store, leg)
                    return None                          # agent_index does not move
                leg["attempts"][-1].update(detail=leg["start_error"], exit_code=exit_code)
                leg["first_input"] = {"session": found.value, "answer": verdict["answer"],
                                      "witness": verdict["witness"], "retained": True, "at": utc_now()}
                save_leg(store, leg)
                return finish(store, runtime, "crashed",
                              first_input_stop_detail(found.value, leg["socket"], role, leg.get("agent"),
                                                      verdict["answer"], verdict["witness"]))
            leg["attempts"][-1].update(status="start_refused", detail=leg["start_error"],
                                       exit_code=exit_code, end=utc_now())
            leg["agent_index"] = index + 1
            save_leg(store, leg)
            continue
        leg["attempts"][-1].update(session=leg["session"], status="running")
        leg.setdefault("own_sessions", []).append(leg["session"])
        save_leg(store, leg)
        return None


# @beacon[
#   id=oc-relay@defer_step_up,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Archives the typed unstarted step-up leg and its attempts atomically through RelayStore, preserving its socket without charging a cap slot before independent work or step_up_wait.,
# ]
def defer_step_up(store: RelayRun, leg: dict) -> None:
    """Keep the exhausted list as evidence without counting an unstarted leg."""
    leg["phase"] = "step_up_deferred"
    save_leg(store, leg)
    store.writer.defer_or_archive_leg(
        store.series, leg["leg"], disposition="step_up_deferred",
        step_up_unavailable={"agents": leg["agent_list"],
                             "detail": leg.get("start_error") or "No step-up seat is armed"})


def select_next_run(state: dict) -> dict | None:
    previous = state["legs"][-1] if state["legs"] else None
    credited = previous and previous.get("credited")
    value = previous.get("addendum") if credited else None
    pieces, done = state["plan"]["pieces"], set(state["done"])
    available = bool(state["cast"]["step_up"]) and not state.get("step_up_unavailable")
    request = (previous.get("evaluation") or {}).get("step_up") if credited else None
    reopened = state["reopened"]
    if request and request["piece"] not in done and available and prerequisites_met(request["piece"], done, pieces):
        pid = request["piece"]
        selected = {"role": "step-up implementer", "pieces": [pid],
                    "step_up": {"piece": pid, "reason": state["pending"].get(pid, request["reason"])}}
    else:
        selected = next_seat(pieces, done, previous=previous["header"] if credited else None,
                             addendum=value, pending=state["pending"],
                             step_up_available=available, reopened=reopened)
    if selected and selected["role"] == "step-up implementer" and not available:
        # A stronger-seat continuation may not go down; only independent pieces
        # are diverted, and the original piece remains in pending.
        selected = next_seat(pieces, done, pending=state["pending"], step_up_available=False, reopened=reopened)
    return selected


# @beacon[
#   id=oc-relay@prepare_next,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Selects active plan rows, closes on completion or leg cap, or opens the next typed leg; recovers a lost leg capture by scanning live series children by title substring and parsing leg headers.,
# ]
def prepare_next(store: RelayRun, runtime: Runtime) -> int | None:
    """Close or prepare the next run, preserving credit and repair evidence in its note."""
    state = store.read()
    if state["cancel_requested"]:
        return finish(store, runtime, "cancelled", "The running leg's landing was processed; no further start")
    previous = state["legs"][-1] if state["legs"] else None
    selected = select_next_run(state)
    if selected is None:
        if previous and previous.get("credited") and previous["addendum"]["landing"] == "next":
            previous["landing"] = "next → done"
            series_result = None if previous.get("has_series_result") else "missing"
            save_leg(store, previous, series_result=series_result)
        return close_series(store, runtime)
    not_credited = previous["leg"] if previous and previous.get("credited") is False else None
    if len(state["legs"]) >= state["options"]["legs"]:
        detail = "C17 · cap_reached · Pieces remain at the leg cap"
        if not_credited is not None:
            detail += f"; leg {not_credited}'s landing was not credited"
        return close_series(store, runtime, reason="cap_reached", detail=detail, code=3)
    if not selected["pieces"]:
        return finish(store, runtime, "step_up_wait", "Independent pieces are done; the handed-up work needs a step-up seat")
    h = {**state["first_header"], **selected, "standing_prompt": state["standing_prompt"],
         "leg": len(state["legs"]) + 1, "ruling": state["ruling"]}
    title = f"⏳ {state['unit']} · S{state['n']} Leg {h['leg']} · {h['role']}"
    note = leg_note(h, state["addenda"], reopened=state["reopened"].get(h["pieces"][0]),
                    not_credited=not_credited, series_ap=store.series)
    # A crash between creation and state publication is recovered by header identity.
    socket = next((item["socket"] for item in state.get("unstarted_step_ups", [])
                   if item["header"] == h), None)
    for child in runtime.children(state["series"]):
        if title in child["name"]:
            _, existing = runtime.read(child["uuid"])
            try:
                if parse_leg_header(existing)["series_leg"] == h:
                    socket = child["uuid"]
                    break
            except FormError:
                pass
    socket = socket or runtime.capture(state["series"], title, note, record_kind="socket")
    leg = {"leg": h["leg"], "socket": socket, "header": h, "session": None, "phase": "prepared",
           "agent": None, "start": None, "end": None, "checks": []}
    store.writer.open_leg(
        store.series, leg_num=h["leg"], role=h["role"], socket_ap=socket, header=h,
        phase="step_up" if h["role"] == "step-up implementer" else
              "remediation" if h["pieces"][0] in state["reopened"] else "build",
        assigned_pieces=h["pieces"], status="prepared", agent="", base_sha=state["credited_head"] or "")
    return None


# @beacon[
#   id=oc-relay@owner,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Detached one-leg owner loop: claims ownership via RelayStore.current_owner_witness, polls seats via 5 s wait_leg/wait_back/resume_leg and Runtime.stall, reads live leg socket and standing prompt notes for L1/C1 alongside committed relay_leg_handups, runs delegated piece checks, and drives close_series.,
# ]
def owner(store: RelayRun, *, runtime: Runtime | None = None) -> int:
    """Own leg starts, landed evaluations, same-seat repairs and the journaled close. A session found for a
    starting leg is adopted only through the first-input owner (classify_found_start), else retained with one
    crashed stop."""
    runtime = runtime or Runtime()
    import oc_backend
    initial = store.read()
    if initial.get("outcome") and (initial.get("report") or initial.get("report_error")):
        print_report_head(initial)
        return initial["outcome"]["code"]
    witness = RelayStore.current_owner_witness()
    store.writer.claim_owner(store.series, owner_pid=witness[0], owner_start=witness[1], owner_boot_id=witness[2])
    try:
        while True:
            state = store.read()
            if state.get("closing"):
                return close_series(store, runtime)
            if (state.get("piece_check_phase") or {}).get("active"):
                import relay_piece_checks
                outcome = relay_piece_checks.advance_piece_checks(store, runtime)
                if outcome["state"] == "pending":
                    continue
                if outcome["state"] == "continued":
                    continue
                return finish(store, runtime, outcome.get("reason", "check_due"),
                              outcome.get("detail", ""), landing_stop=outcome.get("landing_stop", "held"))
            phase = state.get("piece_check_phase") or {}
            if phase.get("transitioned") and phase.get("stop"):
                stop = phase["stop"]
                return finish(store, runtime, stop["reason"], stop["problem"], landing_stop=stop.get("landing_stop"))
            if not state["legs"]:
                if (code := prepare_next(store, runtime)) is not None:
                    return code
                continue
            leg = copy.deepcopy(state["legs"][-1])
            if leg["phase"] == "processed":
                if (code := prepare_next(store, runtime)) is not None:
                    return code
                continue
            if not leg["session"]:
                if state["cancel_requested"]:
                    return finish(store, runtime, "cancelled", "No leg is running; no further start")
                if leg["phase"] == "starting":
                    found = runtime.find_session(leg["socket"])
                    if found.status == "unknown":
                        now = time.time()
                        mapped = wait_mapping(5, text=found.detail, now=now, unknown_since=leg.get("unknown_since"),
                                              unknown_minutes=state["options"]["unknown_minutes"])
                        leg["unknown_since"] = (mapped.data or {}).get("unknown_since", leg.get("unknown_since"))
                        leg["checks"] = [mapped.record()]
                        save_leg(store, leg)
                        if mapped.status == "stop":
                            return finish(store, runtime, mapped.reason, mapped.detail)
                        time.sleep(1)
                        continue
                    prior = {s for s in (a.get("session") for a in leg.get("attempts", [])) if s} | set(
                        leg.get("own_sessions", []))
                    if found.value and found.value not in prior:
                        # A session this start created: finished and adopted through the first-input owner,
                        # or retained with one crashed stop. One this leg had before is not this start's.
                        verdict = classify_found_start(runtime, found.value)
                        leg["first_input"] = {"session": found.value, "answer": verdict["answer"],
                                              "witness": verdict["witness"], "retained": not verdict["adopt"],
                                              "at": utc_now()}
                        if verdict["adopt"]:
                            leg["session"] = found.value
                        else:
                            save_leg(store, leg)
                            return finish(store, runtime, "crashed",
                                          first_input_stop_detail(found.value, leg["socket"],
                                                                  leg["header"]["role"], leg.get("agent"),
                                                                  verdict["answer"], verdict["witness"]))
                    else:
                        leg["session"] = None
                if not leg["session"]:
                    if (terminal := start_with_fallback(store, runtime, leg)) is not None:
                        return terminal
                    if leg["phase"] == "step_up_deferred":
                        continue
                leg["phase"] = "running"
                own = leg.setdefault("own_sessions", [])
                if leg["session"] not in own:
                    own.append(leg["session"])
                save_leg(store, leg)
            if leg["phase"] != "landed":
                if leg["phase"] == "back":
                    observed, terminal = observe_back(store, runtime, leg, state["options"])
                    if terminal is not None:
                        return terminal
                    code, text = observed["code"], observed["text"]
                else:
                    code, text = runtime.wait_leg(leg["session"])
                if code in (0, 4) and leg["phase"] == "running" and not leg.get("evaluations"):
                    first = runtime.first_turn_error(leg["session"])
                    if first.status == "unknown":
                        leg.setdefault("observation_flags", []).append(unavailable("start", first).record())
                    elif first.value:
                        attempts = leg.setdefault("attempts", [{"agent": leg["agent"], "session": leg["session"],
                                                                "start": leg["start"]}])
                        attempts[-1].update(status="provider_error", detail=first.detail, end=utc_now())
                        leg.update(session=None, phase="prepared", agent_index=leg.get("agent_index", 0) + 1,
                                   start_error=first.detail)
                        save_leg(store, leg)
                        continue
                mapped = wait_mapping(code, text=text, unknown_since=leg.get("unknown_since"), now=time.time(),
                                      unknown_minutes=state["options"]["unknown_minutes"])
                if code == 5 and mapped.data:
                    leg["unknown_since"] = mapped.data["unknown_since"]
                elif code != 5:
                    leg["unknown_since"] = None
                stall = runtime.stall(leg["session"], state["options"]["stall_minutes"])
                leg["last_wait"] = {"code": code, "text": text}
                leg["stall"] = {"status": stall.status, "value": stall.value, "detail": stall.detail}
                leg["checks"] = [mapped.record()]
                if mapped.status == "stop":
                    save_leg(store, leg)
                    return finish(store, runtime, mapped.reason, mapped.detail)
                stalled = unavailable("W2", stall) or (
                    Check("W2", "stop", "stalled", str(stall.value)) if stall.value["stalled"] else Check("W2", "pass"))
                leg["checks"].append(stalled.record())
                if stalled.status == "unknown":
                    observations = leg.setdefault("observation_flags", [])
                    if stalled.record() not in observations:
                        observations.append(stalled.record())
                save_leg(store, leg)
                if stalled.status == "stop":
                    return finish(store, runtime, stalled.reason, stalled.detail)
                if code != 0:
                    continue
                leg.update(phase="landed", end=utc_now())
                if leg.get("back"):
                    leg["back"]["phase"] = "landed"
                save_leg(store, leg)
            prompt = Evidence("unknown")
            try:
                name, body = runtime.read(leg["socket"])
                title, note = known(name), known(body)
            except Exception as exc:
                flag = Check("L1", "unknown", detail=f"Leg socket read failed: {exc}").record()
                observed = leg.setdefault("observation_flags", [])
                if flag not in observed:
                    observed.append(flag)
                    leg["checks"] = [flag]
                    save_leg(store, leg)
                if store.read()["cancel_requested"]:
                    return finish(store, runtime, "cancelled", "The landing socket could not be read; no further start")
                time.sleep(1)
                continue
            try:
                _, body = runtime.read(state["standing_prompt"]["ap"])
                prompt = known(body)
            except Exception as exc:
                prompt = Evidence("unknown", detail=f"Standing prompt read failed: {exc}")
            state = store.read()
            submitted_leg = next(item for item in state["legs"] if item["leg"] == leg["leg"])
            submission = submitted_leg.get("handup")
            previous_evaluation = (submitted_leg.get("evaluations") or [{}])[-1]
            if ((previous_evaluation.get("result") or {}).get("action") == "back"
                    and submission and submission["submission_attempt"] <=
                    (previous_evaluation.get("addendum") or {}).get("submission_attempt", 0)):
                submission = None
            previous_head = state["credited_head"]
            facts = Evidence("n/a", detail="F has not been reached in this evaluation")
            ctx = Landing(state["plan"], leg["header"], set(state["done"]), note, title, prompt, facts,
                          known(Check("W", "pass")), Evidence(**leg.get("stall", {"status": "n/a",
                              "detail": "A resumed landed leg needs no live stall observation"})),
                          state["spills"], state["pending"], len(state["legs"]), state["options"]["legs"],
                          prompt_digest=state["standing_prompt"]["sha256"], reopened=set(state["reopened"]),
                          destructive_ruling=leg.get("destructive_ruling"),
                           record_format=record_format_of(state),
                           handup=known(submission) if submission else Evidence(
                               "unknown", detail="No new committed relay land submission for this landing"),
                           standing=state["standing_lines"])
            pending_eval = leg.get("evaluation_pending")
            if pending_eval:
                load_evaluation_detail(pending_eval)
            if not pending_eval:
                pending_eval = {"number": len(leg.get("evaluations", [])) + 1}
                leg["evaluation_pending"] = pending_eval
                save_leg(store, leg)
            def gather(context):
                context.ledger = runtime.ledger(leg["session"], leg["start"], state["options"]["worktree"], state["options"]["scratch"],
                                               roots=leg.get("own_sessions", [leg["session"]]))
                context.git = git_facts(state["options"]["worktree"], previous_head,
                    acceptance_files=state["plan"]["series"]["acceptance_files"], test_paths=state["plan"]["series"]["tests"]["paths"])
                context.receipts = recorded_receipts(state, leg["leg"])
                baseline = state.get("acceptance_baselines")
                context.acceptance = Evidence(**baseline) if baseline is not None else Evidence(
                    "n/a", detail="P0 has not completed; no acceptance baseline exists yet")
                context.facts = build_facts(context, leg)
                pending_eval["ledger"] = evidence_record(context.ledger)
                pending_eval["gathered"] = context.facts
                save_leg(store, leg)
            ctx.facts_builder = gather
            ctx.claim_batch = lambda: measured_claims(state, runtime, ctx.git, leg_num=leg["leg"], relay_run=store)
            def running_command(command):
                if command is None:
                    pending_eval.pop("running_command", None)
                else:
                    pending_eval["running_command"] = command
                save_leg(store, leg)
            ctx.on_claim = running_command
            ctx.on_check = lambda checks: (pending_eval.update(checks=list(checks)), save_leg(store, leg))
            if pending_eval.get("result") is not None:
                result = pending_eval["result"]
                ctx.addendum, ctx.raw_addendum = pending_eval.get("addendum"), pending_eval.get("raw_addendum", "")
                ctx.git = Evidence(**pending_eval["git"])
                ctx.facts = pending_eval["facts"]
            else:
                try:
                    result = landing_check(ctx)
                except Exception as exc:
                    result = {"action": "stop", "reason": "internal error", "detail": str(exc),
                              "checks": ctx.reached, "flags": [], "step_up": None}
                    pending_eval.update(git=evidence_record(ctx.git), addendum=ctx.addendum, raw_addendum=ctx.raw_addendum)
                    partial = ctx.facts or {"leg": leg["leg"], "ledger": evidence_record(ctx.ledger),
                                            "git": evidence_record(ctx.git)}
                    append_evaluation_facts(store, runtime, leg, partial, result)
                    raise
                pending_eval.update(git=evidence_record(ctx.git), addendum=ctx.addendum, raw_addendum=ctx.raw_addendum)
            append_evaluation_facts(store, runtime, leg, ctx.facts or build_facts(ctx, leg), result)
            history = leg.setdefault("evaluations", [])
            if not any(item["number"] == pending_eval["number"] for item in history):
                history.append(copy.deepcopy(pending_eval))
            facts = ctx.git
            leg["checks"], leg["evaluation"] = result["checks"], result
            leg["git"] = facts.value if facts.status == "available" else None
            leg["has_series_result"] = bool(submitted_leg.get("has_series_result"))
            if ctx.addendum:
                leg["addendum"], leg["raw_addendum"] = ctx.addendum, ctx.raw_addendum
            credit = bool(ctx.addendum and result.get("complete"))
            leg_flags = [{**flag, "leg": leg["leg"]} for flag in leg.get("observation_flags", []) + result["flags"]]
            if credit and not pending_eval.get("credited"):
                claimed = set(ctx.addendum["pieces_done"])
                done = set(state["done"]) | claimed
                pending = dict(state["pending"])
                for check in result["checks"]:
                    if check["id"] == "C12" and check["status"] in ("step_up", "pending"):
                        pending[check["data"]["piece"]] = check["data"]["reason"]
                    if check.get("step_up"):
                        pending[check["step_up"]["piece"]] = check["step_up"]["reason"]
                pending = {pid: reason for pid, reason in pending.items() if pid not in done}
                spills = next((c["data"] for c in result["checks"] if c["id"] == "C16"), state["spills"])
                held = {item["piece"] for cause in result["causes"] if cause["id"] == "C14a"
                        for item in cause["data"]}
                updates = []
                for piece_row in state["_piece_rows"]:
                    pid = piece_row["piece_id"]
                    update = {"piece_id": pid, "spills": (spills or {}).get(pid, 0),
                              "step_up_pending": pid in pending, "step_up_reason": pending.get(pid)}
                    if pid in pending:
                        update["state"] = "handed_up"
                    if pid in claimed and pid not in held:
                        update.update(reopened_ruling_ap=None, reopened_check_ap=None)
                    updates.append(update)
                recording = None
                if state["acceptance_baselines"] is None and "P0" in claimed:
                    baseline = acceptance_baselines(state["plan"], facts)
                    recording = acceptance_columns(record_acceptance(
                        "P0", {}, baseline["value"] or {}, state["plan"]["series"]["acceptance_files"],
                        (facts.value or {}).get("head"), after_landing=[leg["leg"], pending_eval["number"]]))
                    recording["after"] = baseline["value"] or {}
                # Evaluation metadata is durable before the one atomic credit transaction.
                save_leg(store, leg)
                try:
                    store.writer.credit_landing(
                        store.series, leg["leg"], pending_eval["number"],
                        head_sha=(facts.value or {}).get("head") if facts.status == "available" else None,
                        leg_status="processed" if result["action"] in ("continue", "step_up") else leg["phase"],
                        raw_addendum=leg.get("raw_addendum"), checks=measurement_summary(result["checks"]),
                        has_series_result=leg["has_series_result"], pieces_done=sorted(claimed),
                        piece_updates=updates, leg_flags=measurement_summary(leg_flags),
                        acceptance_recording=recording, expected_version=store.read()["revision"])
                except RelayConflict:
                    continue
                pending_eval["credited"] = True
                # The retained history entry was copied before the credit was
                # recorded; update it, so the published evaluation pointer
                # reports the credit the owner just applied.
                for entry in history:
                    if entry["number"] == pending_eval["number"]:
                        entry["credited"] = True
            else:
                store.writer.replace_leg_flags(store.series, leg["leg"], measurement_summary(leg_flags))
                if facts.status == "available" and facts.value.get("head"):
                    store.writer.update_series(store.series, head_sha=facts.value["head"])
            leg["credited"] = credit
            if result["action"] in ("continue", "step_up"):
                leg["phase"] = "processed"
                leg.pop("evaluation_pending", None)
            save_leg(store, leg)
            if result["action"] == "back":
                if (terminal := send_back(store, runtime, leg, result)) is not None:
                    return terminal
                continue
            if result["action"] == "stop":
                if result["reason"] == "cap_reached":
                    leg["phase"] = "processed"
                    leg.pop("evaluation_pending", None)
                    save_leg(store, leg)
                    return close_series(store, runtime, reason="cap_reached", detail=result["detail"], code=3)
                kind = ("held" if result["complete"] else
                        "destructive" if result["reason"] == "check_failed: destructive" else None)
                if (kind == "held" and state.get("piece_check")
                        and result.get("causes")
                        and all(cause["id"] == "C14a" for cause in result["causes"])):
                    # An exclusively C14a held cause set with an armed standing
                    # delegation enters the automatic check phase; every other
                    # held stop keeps its Conductor stop with all causes.
                    held = [item["piece"] for cause in result["causes"] if cause["id"] == "C14a"
                            for item in cause["data"]]
                    order = [p["id"] for p in state["plan"]["pieces"]]
                    queue = sorted(set(held), key=order.index)
                    reasons = {item["piece"]: item["detail"] for cause in result["causes"]
                               if cause["id"] == "C14a" for item in cause["data"]}

                    if not (store.read().get("piece_check_phase") or {}).get("active"):
                        store.writer.set_piece_check_phase(
                            store.series, active=True, leg_num=leg["leg"], evaluation_num=pending_eval["number"],
                            queue=queue, reasons=reasons, cause_detail=cause_lines(result["causes"]))
                        store.writer.update_series(store.series, state="checking")
                    continue
                return finish(store, runtime, result["reason"], result["detail"], landing_stop=kind)
    except Exception as exc:
        return finish(store, runtime, "internal error", str(exc), code=1)


def rearm_line(series: str, maximum: float = 6900) -> str:
    return (f'bash {stable_entry("scripts/oc.sh", origin=__file__)} relay wait --series "{series}" --max {maximum:g}')


# @beacon[
#   id=oc-relay@wait,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Opens RelayRun (Store.open()) and polls SQLite every 1 s via wait_run, consuming interim_return through RelayStore version CAS once and returning the terminal report or exit 2 rearm with owner_alive.,
# ]
def wait(args, *, clock=time.monotonic, sleep=time.sleep) -> int:
    with RelayRun(args.series) as store:
        return wait_run(store, args, clock=clock, sleep=sleep)


def wait_run(store, args, *, clock, sleep):
    deadline = clock() + args.max
    while True:
        state = store.read()
        if (state.get("interim_return") or {}).get("report") and not state["interim_return"]["consumed"]:
            try:
                store.writer.consume_interim_return(store.series, expected_version=state["revision"])
            except RelayConflict:
                continue
            interim = state["interim_return"]
            print_report_head({**state, "outcome": interim["outcome"], "report": interim["report"]})
            return 0
        # Publication is complete after capture (or after an explicit capture error).
        if state.get("outcome") and (state.get("report") or state.get("report_error")):
            print_report_head(state)
            return state["outcome"]["code"]
        if clock() >= deadline:
            import oc_doorbell
            bg = oc_doorbell.background_how(oc_doorbell.nearest_runtime(os.environ)).replace("3600000", "7200000")
            print(f"Still running: {store.series} · owner alive: {owner_alive(state)}", flush=True)
            print(rearm_line(store.series, args.max), flush=True)
            print(f"🛎️ Re-arm that wait {bg}, then end your turn.", flush=True)
            return 2
        sleep(min(1, max(0, deadline - clock())))


def status(args) -> int:
    with Store.reader() as reader:
        series = ([args.series] if args.series else
                  [row["series_ap"] for row in room_data(Room.over(reader).relay_series(limit=2**63 - 1))["items"]])
    result = []
    for series_ap in series:
        state = read_series(series_ap)
        leg = state["legs"][-1] if state["legs"] else {}
        evaluation = leg.get("evaluation_pending") or {}
        checks = evaluation.get("checks") or leg.get("checks", [])
        result.append({"series": state["series"], "owner_alive": owner_alive(state), "current_leg": leg.get("leg"),
                       "session": leg.get("session"), "phase": leg.get("phase", "preparing"), "last_landing": leg.get("landing") or
                       (leg.get("addendum") or {}).get("landing"),
                       "last_check": checks[-1] if checks else None, "outcome": state.get("outcome"),
                       "running_command": evaluation.get("running_command"), "audit": state["audit"]})
    if args.json:
        print(json.dumps(result[0] if args.series else result, ensure_ascii=False, indent=2))
    else:
        for row in result:
            print(f"{row['series']} · owner alive: {row['owner_alive']} · leg {row['current_leg']} · "
                  f"{row['phase']} · last landing: {row['last_landing']} · last check: {row['last_check']}")
            if row["running_command"]:
                print(f"Running command: {row['running_command']}")
            if covered := row["audit"].get("covered_by"):
                print(f"Audit covered by {covered['series']} · report {covered['report']}")
    return 0


def apply_seats(state: dict, args) -> None:
    if getattr(args, "agent", None) is not None:
        state["cast"]["step_down"] = agent_list(args.agent)
    if getattr(args, "step_up_agent", None) is not None:
        state["cast"]["step_up"] = step_up_agents(args.step_up_agent)
    if getattr(args, "piece_check_agent", None) is not None:
        state["cast"]["piece_check"] = step_up_agents(args.piece_check_agent)
    for flag, key in (("implementer_agent", "implementer"), ("finder_agent", "finder"),
                      ("adjudicator_agent", "adjudicator")):
        value = getattr(args, flag, None)
        if value is not None:
            state["cast"][key] = None if value == "none" else quick_cast_agent(value)


def seats(args, *, runtime: Runtime | None = None) -> int:
    runtime = runtime or Runtime()
    with RelayRun(args.series) as store:
        while True:
            state = store.read()
            proposed = copy.deepcopy(state)
            apply_seats(proposed, args)
            validate_cast(proposed["cast"], runtime)
            changes = {key: value for key, value in proposed["cast"].items() if value != state["cast"].get(key)}
            try:
                store.writer.update_cast(store.series, **changes, expected_version=state["revision"])
                break
            except RelayConflict:
                continue
        print(json.dumps(store.read()["cast"], ensure_ascii=False))
    return 0


def cancel(args) -> int:
    with RelayRun(args.series) as store:
        require_program_hold(store.read().get("program"))
        store.writer.request_cancel(store.series)
        print(f"Cancellation recorded: {store.series}; a running leg is not interrupted")
    return 0


class ResumeOrder(argparse.Action):
    """Keep each order's modifiers next to it, without validating ahead of admission.

    prose_flag converts --step-up-reason-file through the shared reader before this action runs, so both
    spellings append the same (flags, TEXT) pair in command-line order.
    """

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, [*(getattr(namespace, self.dest) or []), (option_string, values)])


def checked_orders(flags, done, reopened, planned):
    orders = []
    current = None
    for flag, value in flags:
        if flag in ("--reopen", "--step-up"):
            current = {"flag": flag, "piece": value}
            orders.append(current)
        elif flag == "--check":
            require(current and current["flag"] == "--reopen", "--check must follow its --reopen")
            current["check"] = value
        elif flag in ("--step-up-reason", "--step-up-reason-file"):
            require(current, "--step-up-reason must follow a --reopen or --step-up")
            current["reason"] = value
        else:
            require(False, f"unknown ordered flag {flag}")
    reopening = set()
    for order in orders:
        flag, pid = order["flag"], order["piece"]
        if flag == "--reopen":
            require(pid in done, f"--reopen {pid} names a piece not in the done set")
            require(pid not in reopening, f"--reopen {pid} was given twice")
            require(order.get("check", "").strip(), f"--reopen {pid} needs --check")
            reopening.add(pid)
        else:
            require(pid in planned, f"--step-up {pid} names an unknown piece")
            require(pid not in done and pid not in reopened, f"--step-up {pid} needs an undone piece that is not re-opened")
            require(order.get("reason", "").strip(), f"--step-up {pid} needs --step-up-reason")
    return orders


def acceptance_for_resume(state, plan, args):
    """Read the head and compare its list and bytes before allowing any adoption."""
    named = list(dict.fromkeys(args.acceptance_changed))
    paths = list(dict.fromkeys(plan["series"]["acceptance_files"]))
    original = set(state["plan"]["series"]["acceptance_files"])
    baseline = state["acceptance_baselines"]
    before = (baseline or {}).get("value") or {}
    last = next((leg for leg in reversed(state["legs"]) if leg.get("evaluation")), None)
    landing_key = [last["leg"], last["evaluations"][-1]["number"]] if last else None
    last_bytes = (last.get("git") or {}).get("acceptance") if last else None
    # An adopted recording is already authorized at this stop. If the next
    # start refuses before another landing, do not demand it be adopted again.
    adopted_here = any(record["kind"] == "rerecorded" and record["after_landing"] == landing_key
                       for record in state["acceptance_recordings"])
    before_bytes = {path: value["sha256"] for path, value in before.items()}
    reference = before_bytes if (named or adopted_here or last_bytes is None
                                 or last.get("landing_stop") == "back") else last_bytes
    unlisted = sorted((set(paths) ^ original) - set(named))
    issues = []
    if unlisted:
        issues.append("Acceptance list changed without --acceptance-changed: "
                      + ", ".join(f"{path} ({'dropped' if path in original else 'added'})" for path in unlisted))
    git = git_facts(state["options"]["worktree"], None, acceptance_files=paths,
                    baseline_worktree=False, check_acceptance=bool(named))
    if named or (paths and baseline is not None and not issues):
        require(git.status == "available" and git.value.get("head"),
                "Acceptance files need a readable git worktree at the head")
    if git.status == "available" and git.value.get("head") and (named or baseline is not None):
        current = git.value.get("acceptance", {})
        changed = [path for path in paths if path in original and path not in named
                   and current.get(path) != reference.get(path)]
        if changed:
            issues.append("Acceptance bytes changed without --acceptance-changed: " + ", ".join(changed))
    require(not issues, "\n".join(issues))
    if not named:
        return git, None, None
    require_committed_acceptance(paths, git, at="head")
    after = dict(before)
    head = git.value["head"]
    for path in named:
        if path in paths:
            after[path] = {"sha256": git.value["acceptance"][path], "commit": head}
        else:
            after.pop(path, None)
    recording = record_acceptance("rerecorded", before, after, named, head, ruling=args.ruling, after_landing=landing_key)
    return git, evidence_record(known(after)), recording


def done_conditions_changed(old_plan, new_plan, done):
    def conditions(plan):
        return {piece["id"]: {item["id"]: (item.get("run"), item.get("expect")) for item in piece["done_when"]}
                for piece in plan["pieces"] if piece["id"] in done}

    def unmatched(left, right):
        return sorted(json.dumps(left[key], sort_keys=True) for key in left.keys() - right.keys()
                      if left[key] != (None, None))

    old, new = conditions(old_plan), conditions(new_plan)
    for pid in done:
        before, after = old[pid], new[pid]
        if any(before[key] != after[key] for key in before.keys() & after.keys()):
            return True
        # A pure id rename should not fire admission 5; adding or dropping a
        # command or expectation should. Match renamed bodies by their form.
        if unmatched(before, after) != unmatched(after, before):
            return True
    return False


def require_done_tests(runtime, state, plan, git, reopening):
    failed = []
    with measured_claims(state, runtime, git, scope="resume") as run:
        for pid, item in claim_items(plan["pieces"], set(), set(state["done"])):
            receipt = run(item, git)
            if pid in reopening:
                continue
            if receipt.status != "available":
                failed.append(f"{pid} · {item['id']} · cannot run: {receipt.detail}")
            elif not claim_matches(item, receipt.value):
                failed.append(f"{pid} · {item['id']} · red: {item['run']} (exit {receipt.value['exit']})")
    require(not failed, "Done-piece tests at the head did not pass:\n" + "\n".join(failed))


# @beacon[
#   id=oc-relay@prepare_resume_inputs,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Prepares read-only resume admission by re-reading and re-parsing the live standing prompt note (parse_piece_block, standing_lines, prompt_sha256), validating plan preservation, acceptance recordings, test measurements and orders before apply_resume CAS.,
# ]
def prepare_resume_inputs(state, args, runtime: Runtime) -> dict | None:
    """Check every owed admission item except the live owner; return the inputs to
    apply only on success. Public resume adds the owner-not-alive check; the relay's
    own check transition rechecks its witness and revision under the series lock."""
    flags = args.orders or []
    if state.get("closing") or args.audit_deferred:
        orders = sorted({flag for flag, _ in flags} | ({"--acceptance-changed"} if args.acceptance_changed else set()))
        if orders and state.get("closing"):
            raise FormError("The legs are over; cannot take orders: " + ", ".join(orders))
        verdict = state["audit"]["verdict"]
        if args.audit_deferred:
            require(verdict == "deferred", "--audit-deferred requires a deferred series audit")
        else:
            require(verdict != "deferred", "The series close is finished (audit deferred); use --audit-deferred")
            require(not state["audit_progress"].get("complete"), "The series close is finished (audit complete)")
            require(not (state["options"]["round"] and state.get("prescreen_run")),
                    "The series close is finished (--round owes no relay audit)")
        return None

    outcome = state.get("outcome") or {}
    require(not outcome.get("landing_stop") or args.ruling,
            f"--ruling is required after a stop on a landing: {outcome.get('reason')}")
    require(not args.acceptance_changed or args.ruling,
            "--acceptance-changed needs --ruling: " + ", ".join(args.acceptance_changed))
    reopening = {pid for flag, pid in flags if flag == "--reopen"}
    require(not reopening or args.ruling, "--reopen needs --ruling (the DECISION the Re-opened: line names)")
    _, prompt = runtime.read(state["standing_prompt"]["ap"])
    plan = parse_piece_block(prompt)
    lines = standing_lines(prompt)
    planned = {p["id"] for p in plan["pieces"]}
    missing = (set(state["done"]) | set(state["reopened"])) - planned
    require(not missing, "Refreshed plan dropped done or re-opened pieces: " + ", ".join(sorted(missing)))
    git, baseline, recording = acceptance_for_resume(state, plan, args)
    if args.acceptance_changed or done_conditions_changed(state["plan"], plan, state["done"]):
        require_done_tests(runtime, state, plan, git, reopening)
    orders = checked_orders(flags, set(state["done"]), state["reopened"], planned)
    return {"plan": plan, "digest": prompt_sha256(prompt), "git": git, "standing_lines": lines,
            "baseline": baseline, "recording": recording, "orders": orders, "planned": planned}


# @beacon[
#   id=oc-relay@resume_admission,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Admits a public resume in gate order before changing state: the live-owner refusal first, then the factored prepare_resume_inputs checks.,
# ]
def resume_admission(state, args, runtime: Runtime) -> dict | None:
    """Check every owed admission item; return the inputs to apply only on success."""
    require(not owner_alive(state), "The series owner is already running")
    return prepare_resume_inputs(state, args, runtime)


def resume_legs(state: dict, args, admitted: dict) -> None:
    """Apply the ruling and re-enter at the dispatch or evaluation the stop left owed."""
    outcome = state.get("outcome") or {}
    kind = outcome.get("landing_stop")
    last = state["legs"][-1] if state["legs"] else None
    if last is not None:
        pending_eval = last.get("evaluation_pending")
        if pending_eval and (not pending_eval.get("written") or outcome):
            history = last.setdefault("evaluations", [])
            if not any(entry["number"] == pending_eval["number"] for entry in history):
                history.append({**pending_eval, "abandoned": True})
            last.pop("evaluation_pending")
        if kind in ("held", "back"):
            last.update(phase="processed", resumed_after=outcome["reason"])
            if kind == "held":
                # A reopen the relay's own check applied on this landing, before its stop
                # (relay_piece_checks._finish_phase), is that check's application, not a
                # held piece this ruling resolves: it stays in Re-opened.
                applied_here = {c["piece"] for c in state.get("piece_checks") or []
                                if c.get("leg") == last["leg"] and c.get("action") == "reopen"
                                and (state["reopened"].get(c["piece"]) or {}).get("check") == c.get("socket")}
                for cause in last["evaluation"]["causes"]:
                    if cause["id"] == "C14a":
                        for item in cause["data"]:
                            if item["piece"] not in applied_here:
                                state["reopened"].pop(item["piece"], None)
        elif kind == "destructive":
            check = next(c for c in last["evaluation"]["checks"] if c["id"] == "C2")
            ruled = (last.get("destructive_ruling") or {}).get("findings", [])
            last.update(phase="landed", resumed_after=outcome["reason"],
                        destructive_ruling={"ruling": args.ruling, "findings": [*ruled, *check["data"]["findings"]]})
        elif outcome.get("reason") == "start_refused":
            last["agent_index"] = 0

    state["standing_prompt"] = {**state["standing_prompt"], "sha256": admitted["digest"]}
    state["plan"] = admitted["plan"]
    state["pending"] = {pid: reason for pid, reason in state["pending"].items() if pid in admitted["planned"]}
    state["spills"] = {pid: n for pid, n in state["spills"].items() if pid in admitted["planned"]}
    if admitted["git"].status == "available" and admitted["git"].value.get("head"):
        state["head"] = admitted["git"].value["head"]
    if admitted["recording"] is not None:
        state["acceptance_baselines"] = admitted["baseline"]
        state["acceptance_recordings"].append(admitted["recording"])
    for order in admitted["orders"]:
        pid = order["piece"]
        if order["flag"] == "--reopen":
            state["done"].remove(pid)
            record = {"piece": pid, "ruling": args.ruling, "check": order["check"]}
            state["reopened"][pid] = record
            state["reopen_orders"].append(record)
        if order.get("reason", "").strip():
            state["pending"][pid] = order["reason"]
            state["ordered_hand_ups"].append({"piece": pid, "reason": order["reason"], "ruling": args.ruling})

    if last and not last["session"] and (last["phase"] == "prepared" or outcome.get("reason") == "start_refused"):
        # An unstarted header is not allowed to dispatch an obsolete run. An
        # uncertain start (phase 'starting' without refusal) still recovers in owner.
        selected = select_next_run({**state, "legs": state["legs"][:-1]})
        header = last["header"]
        if (not selected or any(header[key] != value for key, value in selected.items())
                or header["standing_prompt"] != state["standing_prompt"] or header["ruling"] != state["ruling"]):
            state.setdefault("unstarted_legs", []).append(state["legs"].pop())


# @beacon[
#   id=oc-relay@resume,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Rearms through typed apply_resume CAS after ordered admission, preserving retired piece checks and acceptance history, then continues the existing owner with a full process witness.,
# ]
def resume(args, *, runtime: Runtime | None = None) -> int:
    """Admit a read-only proposal, then commit its named domain transition under CAS."""
    runtime = runtime or Runtime()
    with RelayRun(args.series) as store:
        while True:
            state = store.read()
            require_program_hold(state.get("program"))
            admitted = resume_admission(state, args, runtime)
            proposed = copy.deepcopy(state)
            apply_seats(proposed, args)
            changes = {key: val for key, val in proposed["cast"].items() if val != state["cast"].get(key)}
            if admitted is not None or changes:
                validate_cast(proposed["cast"], runtime)
            try:
                commit_resume(store, args, admitted, expected_version=state["revision"],
                              cast_updates=changes)
            except RelayConflict:
                continue
            break
        spawn_owner(store)
        print(f"Relay resumed: {store.series}\n{rearm_line(store.series)}")
    return 0


# @beacon[
#   id=oc-relay@commit_resume,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Commits working resume admission, complete leg re-entry, evaluation abandonment and cleared reopen markers in one typed CAS transaction without moving credited heads or losing flags; unfinished closes retain their pre-screen journal.,
# ]
def commit_resume(store, args, admitted, *, expected_version, require_owner_pid=None,
                  finish_piece_check_phase=False, phase_outcome=None, cast_updates=None):
    """Prepare re-entry metadata in memory, then commit the entire working resume through one CAS."""
    state = store.read()
    if state["revision"] != expected_version:
        raise RelayConflict("the relay changed during resume admission")
    revised = copy.deepcopy(state)
    revised["ruling"] = getattr(args, "ruling", None) or state.get("ruling")
    if admitted is not None:
        # The same pure transition prepares leg re-entry and stale prepared-header archival.
        if finish_piece_check_phase and not (revised.get("outcome") or {}).get("landing_stop"):
            revised["outcome"] = {"code": 3, "reason": "check_due", "detail": "", "landing_stop": "held"}
        resume_legs(revised, args, admitted)
    old_outcome = state.get("outcome") or {}
    partial = state["audit_progress"].get("partial")
    reopening_partial = partial if old_outcome.get("reason") == "check_failed: audit_partial" else None
    if admitted is None and not finish_piece_check_phase:
        # apply_resume refreshes a working plan and clears its closing fields.
        # An unfinished audit instead owes the existing close, not another leg.
        store.writer.resume_series(store.series, state="auditing", expected_version=expected_version,
                                    ruling_ap=revised["ruling"])
        if cast_updates:
            store.writer.update_cast(store.series, **cast_updates)
        if reopening_partial:
            run = state["audit_progress"].get(reopening_partial) or {}
            if run.get("id"):
                store.writer.update_audit_slot(store.series, run["id"], slot_phase="running")
        if getattr(args, "audit_deferred", False):
            store.writer.update_series_audit(
                store.series, audit_deferred_flag=True, audit_deferred_report_ap=state.get("report"),
                audit_status="none", audit_complete=False, audit_partial_role=None)
        return store.read()
    orders = admitted["orders"] if admitted else []
    reopen = [{"piece": item["piece"], "check": item["check"], "ruling": revised["ruling"]}
              for item in orders if item["flag"] == "--reopen"]
    handups = [{"piece": item["piece"], "reason": item["reason"], "ruling": revised["ruling"]}
               for item in orders if item.get("reason", "").strip()]
    archived = next((leg["leg"] for leg in state["legs"]
                     if not any(other["leg"] == leg["leg"] for other in revised["legs"])), None)
    cleared_reopens = set(state["reopened"]) - set(revised["reopened"])
    reentries = []
    for leg in revised["legs"]:
        original = next(item for item in state["legs"] if item["leg"] == leg["leg"])
        entry = {"leg_num": leg["leg"]}
        for key, column in (("phase", "status"), ("agent_index", "agent_index"),
                            ("resumed_after", "resumed_after"), ("destructive_ruling", "destructive_ruling")):
            if leg.get(key) != original.get(key):
                entry[column] = leg.get(key)
        pending = original.get("evaluation_pending")
        if pending and not leg.get("evaluation_pending"):
            entry["abandoned_evaluation_num"] = pending["number"]
        if len(entry) > 1:
            reentries.append(entry)
    kwargs = {"expected_version": expected_version, "require_owner_pid": require_owner_pid,
              "ruling_ap": revised["ruling"], "cast_updates": cast_updates,
              "reopen_orders": reopen, "hand_up_orders": handups, "archive_unstarted_leg_num": archived,
              "reopen_audit_partial_role": reopening_partial,
              "audit_deferred": bool(getattr(args, "audit_deferred", False)),
              "deferred_report_ap": state.get("report") if getattr(args, "audit_deferred", False) else None,
              "finish_piece_check_phase": finish_piece_check_phase, "phase_outcome": phase_outcome,
              "leg_reentries": reentries, "cleared_reopens": sorted(cleared_reopens),
              "clear_piece_check_phase": bool(not finish_piece_check_phase and state.get("piece_check_phase"))}
    if admitted:
        recording = acceptance_columns(admitted["recording"]) if admitted.get("recording") else None
        if recording is not None:
            # The recording's paths identify the authorized changes. Its after
            # value is the full new baseline, including every unchanged path.
            recording["before"] = (state.get("acceptance_baselines") or {}).get("value") or {}
            recording["after"] = (admitted.get("baseline") or {}).get("value") or {}
        kwargs.update(standing_prompt_sha256=admitted["digest"], plan_series=admitted["plan"]["series"],
                      pieces=admitted["plan"]["pieces"], standing_lines=stored_standing(admitted["standing_lines"]),
                      acceptance_recording=recording)
        if admitted["git"].status == "available" and admitted["git"].value.get("head"):
            kwargs["head_sha"] = admitted["git"].value["head"]
    store.writer.apply_resume(store.series, **kwargs)
    if not admitted and reopening_partial:
        run = state["audit_progress"].get(reopening_partial) or {}
        if run.get("id"):
            store.writer.update_audit_slot(store.series, run["id"], slot_phase="running")
    if getattr(args, "audit_deferred", False):
        store.writer.update_series_audit(store.series, audit_status="none", audit_complete=False, audit_partial_role=None)
    return store.read()


def heading_rows(note: str):
    """Markdown headings outside fences; never a YAML parser."""
    fenced = None
    for index, line in enumerate(note.splitlines()):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            if fenced is None:
                fenced = stripped[:3]
            elif stripped.startswith(fenced):
                fenced = None
            continue
        if fenced is None:
            match = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
            if match:
                yield index, len(match[1]), match[2]


def section_text(note: str, title: str) -> str | None:
    rows = list(heading_rows(note))
    for index, (line, level, name) in enumerate(rows):
        if name.casefold() == title.casefold():
            end = next((r[0] for r in rows[index + 1:] if r[1] <= level), len(note.splitlines()))
            return "\n".join(note.splitlines()[line + 1:end]).strip()
    return None


# @beacon[
#   id=oc-relay@prescreen_leg_sections,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Projects committed evaluation facts and retained immutable F measurements for the pre-screen; departures come only from final structured hand-up references, never current Workflowy prose.,
# ]
def prescreen_leg_sections(record: dict, runtime: Runtime) -> dict:
    """Project R2's retained facts and raw F rows; no new ledger or tool reader."""
    what_ran, departures, process = [], [], []
    for leg in record["legs"]:
        prefix = {"series": record["series"], "leg": leg["leg"], "socket": leg["socket"]}
        evaluations = leg.get("evaluations") or []
        latest = evaluations[-1] if evaluations else {}
        load_evaluation_detail(latest)
        raw = latest.get("ledger")
        facts = latest.get("facts") or leg.get("facts") or {}
        if raw is None:
            status = "n/a" if not leg.get("session") or facts.get("ledger", {}).get("status") == "n/a" else "unknown"
            raw = {"status": status, "detail": "No F session input exists" if status == "n/a" else
                   "The retained F session rows are unavailable", "value": None}
        if raw["status"] != "available":
            what_ran.append({**prefix, "status": raw["status"], "detail": raw.get("detail", "")})
            process.append({**prefix, "status": raw["status"], "detail": raw.get("detail", "")})
        else:
            data = raw["value"]
            tools = data["tools"]
            edits = [t for t in tools if t.get("edited_paths")]
            last_edit = max((t["ended_at"] for t in edits if isinstance(t.get("ended_at"), (int, float))), default=0)
            unknown_clock = any(not isinstance(t.get("ended_at"), (int, float)) for t in edits)
            tests = []
            for test in facts.get("tests") or []:
                began = test.get("started_at")
                after = ("unknown" if unknown_clock or not isinstance(began, (int, float)) else began >= last_edit)
                if after is not False:
                    tests.append({**test, "after_last_edit": after,
                                  "receipt_tree_hashes": facts.get("receipts") or {
                                      "status": "unknown", "detail": "Receipt facts are unavailable"}})
            what_ran.append({**prefix, "status": "unknown" if unknown_clock or any(
                t["after_last_edit"] == "unknown" or t["exit_code"] == "unknown" or
                t["receipt_tree_hashes"].get("status") == "unknown" for t in tests) else "available",
                "last_edit": last_edit, "tests": tests,
                "receipts": facts.get("receipts") or {"status": "unknown", "detail": "Receipt facts are unavailable"},
                "sessions": facts.get("sessions")})
            scan = destructive_scan(tools, {s["id"] for s in data["sessions"]}, data["worktree"], data["scratch"],
                                    data.get("process_owners"))
            effort = [c for evaluation in evaluations for c in (evaluation.get("result") or {}).get("checks", [])
                      if c["id"] == "C11"]
            process.append({**prefix, "status": "unknown" if scan["unknown"] else "available",
                            "destructive": scan, "effort": effort or {"status": "n/a", "detail": "C11 was not reached"},
                            "totals": facts.get("totals"), "size": {p["id"]: p["size"] for p in record["plan"]["pieces"]
                                if p["id"] in leg["header"]["pieces"]}})
        values = [(e.get("number"), e.get("addendum")) for e in evaluations if e.get("addendum")]
        if not values and leg.get("addendum"):
            values = [(None, leg["addendum"])]
        lines = "\n".join((values[-1][1] if values else {}).get("departures") or [])
        line_evidence = {"status": "available" if lines else "n/a", "text": lines,
                         "detail": "Committed hand-up references"}
        departures.append({**prefix, "status": "unknown" if line_evidence["status"] == "unknown" else
                           "available" if values else "n/a", "addenda": [
                               {"evaluation": number, "departures": value["departures"],
                                "done_when_unsure": value["done_when_unsure"]} for number, value in values],
                           "lines": line_evidence})
    def section(rows):
        return {"status": "unknown" if any(r["status"] == "unknown" for r in rows) else
                "available" if any(r["status"] == "available" for r in rows) else "n/a", "items": rows}
    return {"what_ran": section(what_ran), "departures": section(departures), "process": section(process),
            "final_departures": [final_departures_row(record, leg, runtime) for leg in record["legs"]]}


DEPARTURE_ID = re.compile(r"^(?:[-*]\s*)?(P\d+(?:\.\d+)?\b|S\d+\b)")


def departure_token(text: str) -> str | None:
    """The leading id of an id-bearing departure line: piece, item, standing line or changed path."""
    stripped = text.lstrip()
    if stripped[:2] in ("- ", "* "):
        stripped = stripped[2:]
    match = DEPARTURE_ID.match(stripped)
    if match:
        return match[1]
    token = re.match(r"([\w./\\-]+)", stripped)
    if token and ("/" in token[1] or re.search(r"\.\w{1,8}$", token[1])):
        return token[1]
    return None


def bounded_departures(note: str) -> dict:
    """The leg's own final Departures section text, bounded before any run-on material.

    The section ends before the next Markdown heading of the same or higher
    level, any relay facts fence, a BACK section, another Result, or the note's
    end, whichever comes first; headings inside fences never count. The text is
    preserved as written; the id-bearing entry filter belongs to the published
    projection, not to this bound.
    """
    rows = list(heading_rows(note))
    own = [(index, level) for index, level, name in rows if name.casefold() == "departures"]
    if not own:
        return {"status": "n/a", "detail": "No Departures section is present", "text": None}
    line, level = own[-1]
    lines = note.splitlines(keepends=True)
    end = len(lines)
    for index, next_level, name in rows:
        if index > line and (next_level <= level or name.casefold() == "result"
                             or name.startswith("Relay · BACK")):
            end = min(end, index)
            break
    for fence in yaml_fences(note):
        if fence.start > line and fence.body.partition("\n")[0].rstrip() == "facts:":
            end = min(end, fence.start)
    return {"status": "available", "detail": "",
            "text": "".join(lines[line + 1:end]).strip()}


def departures_entries(text: str, declared: list) -> tuple[list[str], list]:
    """The id-bearing entries and their indented continuations, verbatim, plus unmatched declared entries.

    Unrelated Result prose that follows the entries is not ingested; a
    mismatching id-bearing line is retained as visible audit material, never a
    relay judgment.
    """
    kept, in_entry = [], False
    for line in text.splitlines():
        if not line.strip():
            continue
        if departure_token(line) is not None:
            kept.append(line)
            in_entry = True
        elif in_entry and line[:1] in (" ", "\t"):
            kept.append(line)
        else:
            in_entry = False
    kept_ids = {token for token in (departure_token(line) for line in kept) if token}
    missing = [entry for entry in declared
               if departure_token(entry) not in kept_ids and entry.strip() not in kept]
    return kept, missing


def final_own_departures(note: str) -> dict:
    """The final own Result's Departures section, bounded as `bounded_departures` bounds it.

    The section is taken only from the leg note's final own `## Result` — the
    last Result heading outside fences: a Departures heading that sits only in
    an earlier Result is never used for the final published row. The bound
    itself is unchanged; the evaluation addendum snapshots keep reading the
    whole note.
    """
    rows = list(heading_rows(note))
    results = [index for index, level, name in rows if name.casefold() == "result"]
    if not results:
        return {"status": "n/a", "detail": "No final own Result is present", "text": None}
    lines = note.splitlines(keepends=True)
    return bounded_departures("".join(lines[results[-1]:]))


def final_departures_row(record: dict, leg: dict, runtime: Runtime) -> dict:
    """One report row from the final committed hand-up, never a current Workflowy section."""
    prefix = {"series": record["series"], "leg": leg["leg"], "socket": leg["socket"]}
    evaluations = leg.get("evaluations") or []
    final = evaluations[-1] if evaluations else {}
    value = final.get("addendum") or leg.get("addendum") or {}
    declared = value.get("departures") or []
    kept, missing = list(declared), []
    lines = {"status": "available" if kept else "n/a", "detail": "Committed hand-up references",
             "text": "\n".join(kept) if kept else None}
    row = {**prefix, "evaluation": final.get("number"),
           "status": ("unknown" if lines["status"] == "unknown" else
                      "available" if (declared or kept) else "n/a"),
           "departures": kept, "missing_lines": missing,
            "extraction": "Final committed hand-up references; no live prose extraction",
           "done_when_unsure": value.get("done_when_unsure") or [], "lines": lines}
    if row["status"] == "n/a":
        row["detail"] = "The final committed hand-up declares no departures"
    return row


class RecordDumper(yaml.SafeDumper):
    """A record dumper that expands every shared object instead of aliasing it.

    Record bodies are compared byte for byte between the first publication and
    a replay from the staged manifest, whose JSON round trip keeps no shared
    objects: a what-ran section that shares the receipts object with its
    tests' receipt tree hashes must serialize exactly like its replay, so no
    anchor or alias is ever emitted on the compact path.
    """

    def ignore_aliases(self, data):
        return True


def record_yaml(value) -> str:
    """Serialize one relay record body: safe YAML, anchors and aliases never emitted."""
    return yaml.dump(value, Dumper=RecordDumper, sort_keys=False, allow_unicode=True)


def fenced_note(value) -> str:
    return "```yaml\n" + record_yaml(value) + "```\n"


def prescreen_summary_key(note: str) -> str | None:
    """The existing blind/open evidence key, read only from a complete identity or pointers fence."""
    for fence in yaml_fences(note):
        section = fence.body.partition("\n")[0].rstrip()
        if section not in ("pre_screen:", "pointers:"):
            continue
        try:
            value = yaml.safe_load(fence.body)
            identity = (value.get("pre_screen") or {}).get("blind_evidence") or (
                value.get("pointers") or {}).get("open_evidence") or {}
            return identity.get("key")
        except (yaml.YAMLError, AttributeError):
            continue
    return None


# @beacon[
#   id=oc-relay@capture_recovering,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Publishes or recovers pre-screen summaries across parent children: format 3 scans all children notes for prescreen_summary_key and adopts only an exact body; default format 2 matches children by title substring, reads notes, warns on keyless orphans, and completes prefixes via capture_in_parts.,
# ]
def capture_recovering(runtime: Runtime, parent: str, title: str, note: str, *, record_format=2) -> str:
    """Publish a summary in its pinned format, recovering the same immutable run.

    A same-run non-prefix is a publication conflict. Different or unreadable
    run keys never identify a recovery target, even with the same title and a
    matching prefix. A keyless partial is left untouched and named in a warning.
    Format 3 captures once and adopts only the exact complete same-key note;
    it never calls a multipart helper.
    """
    key = prescreen_summary_key(note)
    if record_format == 3:
        for child in runtime.children(parent):
            _, existing = runtime.read(child["uuid"])
            if key is not None and prescreen_summary_key(existing) == key:
                if existing != note:
                    raise RuntimeError(f"Summary publication conflict: {key} has a different body")
                return child["uuid"]
        return runtime.capture(parent, title, note)
    for child in runtime.children(parent):
        if title in child["name"]:
            _, existing = runtime.read(child["uuid"])
            existing_key = prescreen_summary_key(existing)
            if existing_key is None:
                print(f"Warning: pre-screen summary {child['uuid']} has no readable run key; "
                      "left untouched while a fresh summary is published.", flush=True)
                continue
            if key is None or existing_key != key:
                continue
            if not note.startswith(existing):
                raise RuntimeError(f"Summary publication conflict: {key} is already retained with a different body")
            if existing != note:
                capture_in_parts(runtime, parent, title, note[len(existing):],
                                 handle=child["uuid"], limit=PRESCREEN_PART_BYTES)
            return child["uuid"]
    return capture_in_parts(runtime, parent, title, note, limit=PRESCREEN_PART_BYTES)


# One Workflowy write's size, as the JSON it travels in: a note larger than this is written in parts
# (the large-note rule), since the daemon refuses an oversized request body with HTTP 413.
NOTE_PART_BYTES = 100_000
# Compact writes leave room for JSON quoting and the capture/append call envelope.
# This partitions publication only; it never limits a note, an output or a read.
PRESCREEN_PART_BYTES = NOTE_PART_BYTES - 1_024


def note_parts(note: str, limit: int) -> list[str]:
    """Split a note into parts no larger than `limit` as JSON, with "".join(parts) == note.

    Cuts fall at section starts ("\\n## ") where they can, else at line ends, and inside a line only
    when that one line is larger than a part.
    """
    def size(text):
        return len(json.dumps(text)) - 2   # additive over concatenation; the quotes count once per write
    pieces = []
    for section in re.split(r"(?=\n## )", note):
        if size(section) <= limit:
            pieces.append(section)
            continue
        for line in section.splitlines(keepends=True):
            while size(line) > limit:
                cut = max(1, len(line) * limit // size(line))
                while cut > 1 and size(line[:cut]) > limit:
                    cut -= 1
                pieces.append(line[:cut])
                line = line[cut:]
            pieces.append(line)
    parts, current, current_size = [], "", 0
    for piece in pieces:
        piece_size = size(piece)
        if current and current_size + piece_size > limit:
            parts.append(current)
            current, current_size = "", 0
        current += piece
        current_size += piece_size
    return parts + [current] if current or not parts else parts


# @beacon[
#   id=oc-relay@capture_in_parts,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Captures a first part then appends without separators; an existing handle appends only the caller-verified missing suffix; legacy callers keep their original partition and fresh-capture behavior.,
# ]
def capture_in_parts(runtime: Runtime, parent: str, title: str, note: str, *,
                     handle=None, limit=None) -> str:
    """Capture parts byte for byte, or append a caller-verified missing suffix to an existing handle.

    A failed append leaves the acknowledged parts in place. The pre-screen
    publishers verify the run key and exact prefix on recovery before passing
    its missing suffix here. Format 1 keeps its original partition size and
    fresh-capture behavior. Compact callers reserve JSON quoting and call overhead.
    """
    rest = note_parts(note, NOTE_PART_BYTES if limit is None else limit)
    if handle is None:
        first, *rest = rest
        handle = runtime.capture(parent, title, first)
    for part in rest:
        runtime.append(handle, part, separator="")
    return handle


def blind_trace_rows(trace: list, evidence: str) -> list:
    """The blind page's done-when rows: complete identities, status, counts and closing excerpts.

    Every row of the ordered trace survives, in existing record/piece/item
    order; no top-N or failed-only selection replaces the complete set, and
    each row's locator reads the complete matching raw item in blind evidence.
    """
    rows = []
    for row in trace:
        identity = {"series": row.get("series"), "piece": row.get("piece"), "id": row.get("id")}
        projected = {**identity, "kind": row.get("kind")}
        for key in ("run", "expect", "text"):
            if key in row:
                projected[key] = row[key]
        projected["evidence"] = {"handle": evidence, "section": "done_when_trace",
                                 "key": {"series": row.get("series"), "piece": row.get("piece"),
                                         "item": row.get("id")}}
        if row.get("kind") == "review" or row.get("result") == "review":
            projected.update(status=row.get("status", "n/a"), result="review",
                             detail=row.get("detail", "Left to the auditor"))
        else:
            result = row.get("result") or "unknown"
            caps = ((GREEN_EXCERPT_LINES, GREEN_EXCERPT_CHARACTERS) if result == "green"
                    else (EXCERPT_LINES, EXCERPT_CHARACTERS))
            projected.update(status=row.get("status"), result=result,
                             **output_fields(row.get("value") if row.get("status") == "available" else None,
                                             lines=caps[0], characters=caps[1]))
        rows.append(projected)
    return rows


def blind_base_rows(base_runs: list, evidence: str) -> list:
    """The blind page's base-test rows: one per actual selection and result, with excerpts."""
    rows = []
    for row in base_runs:
        identity = {"series": row.get("series"), "piece": row.get("piece"), "test": row.get("test")}
        projected = {**identity, "status": row.get("status"),
                     "evidence": {"handle": evidence, "section": "base_tests",
                                  "key": {"series": row.get("series"), "piece": row.get("piece"),
                                          "test": row.get("test")}}}
        if row.get("status") != "available":
            projected["detail"] = row.get("detail", "")
        else:
            run = row.get("value") or {}
            caps = ((GREEN_EXCERPT_LINES, GREEN_EXCERPT_CHARACTERS) if run.get("exit") == 0
                    else (EXCERPT_LINES, EXCERPT_CHARACTERS))
            projected.update(**output_fields(run, lines=caps[0], characters=caps[1]))
        rows.append(projected)
    return rows


def blind_integrity_change(entry: dict) -> dict:
    """One changed test file for the blind page: findings, counts, delta names, not inventories.

    The exact existing method and counts are carried with their labels; a
    Python file's zero counted assert statements is measured evidence of the
    ast.Assert scope, never a claim that the file holds no assertions
    (RS-27 is held). A parse failure stays unknown, never zero.
    """
    if entry.get("status") != "available":
        return {"path": entry.get("path"), "status": entry.get("status"), "detail": entry.get("detail", "")}

    def counts(measure):
        return {"functions": len(measure["functions"]), "assertions": measure["assertions"],
                "skips": measure["skips"], "early_returns": measure["early_returns"], "method": measure["method"]}

    before, after = entry["before"], entry["after"]
    row = {"path": entry["path"], "status": "available", "findings": entry.get("findings", []),
           "before": counts(before), "after": counts(after),
           "added": sorted(set(after["functions"]) - set(before["functions"])),
           "removed": sorted(set(before["functions"]) - set(after["functions"]))}
    if str(entry.get("path", "")).endswith(".py"):
        row["assertion_scope"] = ("Python files are measured with ast.Assert statements only; "
                                  "self.assert… call sites are not counted (RS-27 is held)")
    return row


def blind_integrity_section(sections: dict, evidence: str) -> dict:
    """The blind page's test integrity: findings, counts, delta names, digests and rulings."""
    integrity = sections["test_integrity"]
    return {"status": integrity.get("status"),
            "changes": [blind_integrity_change(entry) for entry in (integrity.get("changes") or [])],
            "acceptance": integrity.get("acceptance"),
            "acceptance_recordings": integrity.get("acceptance_recordings"),
            "detail": integrity.get("detail", ""),
            "evidence": {"handle": evidence, "section": "test_integrity", "key": "aggregate"}}


def located_rows(rows: list, evidence: str, section_name: str) -> list:
    """Measured rows with their locators into the open evidence."""
    return [{**row, "evidence": {"handle": evidence, "section": section_name,
                                 "key": {"series": row.get("series"), "leg": row.get("leg")}}}
            for row in rows]


def piece_check_located_rows(rows: list, evidence: str) -> list:
    """Piece-check rows with each row's locator into the open evidence.

    The locator's key is the row's own stable identity — its series, piece and
    check, plus the session that distinguishes two attempts on one check.
    """
    located = []
    for row in rows:
        key = {"series": row.get("series"), "piece": row.get("piece"), "check": row.get("check")}
        if row.get("session") is not None:
            key["session"] = row["session"]
        located.append({**row, "evidence": {"handle": evidence, "section": "piece_checks", "key": key}})
    return located


def evaluation_reference(record: dict, leg: dict, evaluation: dict) -> dict:
    """A reference to one evaluation's canonical body, never a second pasted copy.

    A compact-format evaluation points at its evidence item; a legacy
    evaluation stays at its original leg handle plus evaluation identifier.
    """
    receipt = evaluation.get("evidence") or {}
    row = {"series": record["series"], "leg": leg["leg"], "evaluation": evaluation.get("number")}
    if receipt.get("handle"):
        row["evidence"] = (copy.deepcopy(receipt) if receipt.get("file") else
                           {"handle": receipt["handle"], "section": "facts", "key": receipt.get("key")})
    else:
        row.update(socket=leg["socket"],
                   note="Legacy evaluation: read the leg's own facts fence by evaluation number")
    return row


def read_staged_prescreen(manifest_path) -> dict | None:
    """A complete staged publication manifest, or None; a partial file is never reused."""
    if manifest_path is None:
        return None
    try:
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    required = ("paths", "base", "head", "git", "trees", "trace", "base_runs", "comparisons",
                "sections", "final_departures")
    if isinstance(value, dict) and all(key in value for key in required):
        return value
    return None


def write_staged_prescreen(manifest_path, payload: dict) -> None:
    """Stage the run's complete command results and outgoing data before publication."""
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = manifest_path.with_suffix(".json.partial")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(manifest_path)


def prescreen_manifest_path(state, run_id) -> Path:
    """The absolute path of this run's complete staged pre-screen record."""
    return (Path(state["options"]["scratch"]).expanduser().resolve() / "relay"
            / series_core(state["series"]) / "prescreen" / f"run-{run_id}.json")


# @beacon[
#   id=oc-relay@stage_prescreen_artifacts,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Derives immutable physically separate blind and open JSON artifacts from one complete staged manifest under the existing series lock; runs no commands and publishes no Workflowy notes.,
# ]
def stage_prescreen_artifacts(store: RelayRun, state: dict, staged: dict, *, records=None) -> dict:
    """Stage phase-specific complete values without exposing the mixed recovery manifest."""
    sections = staged["sections"]
    core, run = series_core(state["series"]), staged["run_id"]
    identity = {"record_format": 3, "kind": "prescreen", "series": state["series"], "run": run}
    integrity = sections["test_integrity"]
    blind = {
        "relay_record": {**identity, "key": f"prescreen/{core}/{run}/blind"},
        "paths": staged["paths"], "base": staged["base"], "head": staged["head"],
        "done_when_trace": sections["done_when_trace"], "base_tests": sections["base_tests"],
        "test_integrity": {key: integrity.get(key) for key in (
            "status", "changes", "acceptance", "acceptance_recordings", "detail")},
        "worktrees": staged["trees"],
    }
    departures = staged["final_departures"]
    opened = {
        "relay_record": {**identity, "key": f"prescreen/{core}/{run}/open"},
        "what_ran": sections["what_ran"], "process": sections["process"],
        "departures": {"status": ("unknown" if any(row["status"] == "unknown" for row in departures)
                                  else "available" if any(row["status"] == "available" for row in departures) else "n/a"),
                       "items": departures},
        "test_integrity": {"evaluations": [
            evaluation_reference(record, leg, evaluation)
            for record in (records or report_records(state)) for leg in record["legs"]
            for evaluation in leg.get("evaluations", [])]},
        "cap_gate": copy.deepcopy(state.get("closing") or {}),
    }
    if "piece_checks" in sections:
        opened["piece_checks"] = sections["piece_checks"]
    return {phase: {"payload": body, "artifact": stage_record_artifact(
                        store, state, f"prescreen/run-{run}.{phase}.json", body)}
            for phase, body in (("blind", blind), ("open", opened))}


def file_output_counts(run) -> dict:
    """Observed channel counts and exit only; raw channels and tails stay in their file."""
    fields = output_fields(run, lines=EXCERPT_LINES, characters=EXCERPT_CHARACTERS)
    return {key: value for key, value in fields.items() if not key.endswith("_tail") and key != "excerpted"}


def prescreen_file_rows(section: str, value: dict, handle: str, artifact: dict, body: dict) -> dict:
    """A trace/base report: status counts per piece, actionable rows and exact complete-set locator."""
    rows = value.get("items") or []
    counts, availability, groups, issues = {}, {}, {}, []
    for index, row in enumerate(rows):
        observed = row.get("status", "unknown")
        run = row.get("value") if isinstance(row.get("value"), dict) else None
        if section == "done_when_trace":
            status = row.get("result") or ("review" if row.get("kind") == "review" else "unknown")
        elif observed == "available":
            code = run.get("exit") if run is not None else None
            status = "unknown" if not integer(code) else "green" if code == 0 else "red"
        else:
            status = observed
        counts[status] = counts.get(status, 0) + 1
        availability[observed] = availability.get(observed, 0) + 1
        group = groups.setdefault((row.get("series"), row.get("piece")), {})
        group[status] = group.get(status, 0) + 1
        if status in ("red", "unknown", "not_reached"):
            key = {"series": row.get("series"), "piece": row.get("piece"),
                   "item" if section == "done_when_trace" else "test": row.get("id") or row.get("test")}
            # The stable locator key already names the series, piece and full
            # base selection. Do not paste that long identity a second time.
            fields = (("id", "kind", "run", "expect", "detail") if section == "done_when_trace" else ())
            item = {field: row[field] for field in fields
                    if field in row}
            item.update(status=observed, result=status, **file_output_counts(run))
            # A base selection is an unambiguous command reference; the exact
            # command remains in the selected row rather than being repeated.
            item["evidence"] = file_records.file_locator(handle, key, artifact, body, [section, "items", index])
            issues.append(item)
    return {"status": value.get("status", "unknown"), "count": len(rows), "counts": counts,
            "availability": availability,
            "pieces": [{"series": series, "piece": piece, "counts": group}
                       for (series, piece), group in groups.items()],
            "items": issues, "evidence": file_records.file_locator(handle, "aggregate", artifact, body, [section, "items"])}


def prescreen_file_integrity(body: dict, handle: str, artifact: dict) -> dict:
    """Aggregate integrity report without inventories; every finding and correction stays addressable."""
    value = body["test_integrity"]
    findings = []
    changes = value.get("changes")
    for index, entry in enumerate(changes or []):
        if entry.get("status") != "available" or entry.get("findings"):
            row = blind_integrity_change(entry)
            for field in ("added", "removed"):
                if field in row:
                    row[field] = {"count": len(row[field])}
            row["evidence"] = file_records.file_locator(
                handle, entry.get("path"), artifact, body, ["test_integrity", "changes", index])
            findings.append(row)
    comparisons = value.get("acceptance") or []
    corrections = value.get("acceptance_recordings") or []
    return {
        "status": value.get("status", "unknown"), "detail": value.get("detail", ""),
        "changes": {"count": len(changes) if isinstance(changes, list) else "unknown",
                    "items": findings, "evidence": file_records.file_locator(
                        handle, "aggregate", artifact, body, ["test_integrity", "changes"])},
        "acceptance": report_collection(
            comparisons, handle, artifact, body, ["test_integrity", "acceptance"], "aggregate",
            include=lambda row: row.get("status") == "unknown" or row.get("equal") is False),
        "acceptance_recordings": report_collection(
            corrections, handle, artifact, body, ["test_integrity", "acceptance_recordings"], "aggregate",
            include=lambda row: bool(row.get("ruling"))),
        "evidence": file_records.file_locator(handle, "aggregate", artifact, body, ["test_integrity"]),
    }


def prescreen_file_open_rows(section: str, body: dict, handle: str, artifact: dict) -> dict:
    """Report what-ran/process rows without copying their complete machine projections."""
    value = body[section]
    rows = value.get("items") or []
    counts, issues, measured = {}, [], []
    for index, row in enumerate(rows):
        status = row.get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1
        locator = file_records.file_locator(handle, {"series": row.get("series"), "leg": row.get("leg")},
                                             artifact, body, [section, "items", index])
        prefix = {key: row.get(key) for key in ("series", "leg")}
        if status == "unknown":
            issues.append({**prefix, "status": status, "detail": row.get("detail", ""), "evidence": locator})
        if section == "what_ran":
            tests = row.get("tests") or []
            exits = {}
            receipt_statuses = {}
            for position, test in enumerate(tests):
                code = test.get("exit_code", "unknown")
                exits[str(code)] = exits.get(str(code), 0) + 1
                receipt = test.get("receipt_tree_hashes") or {}
                receipt_status = receipt.get("status", "unknown")
                receipt_statuses[receipt_status] = receipt_statuses.get(receipt_status, 0) + 1
                # Receipt availability is one leg-level observation repeated on
                # every test row. Report that cause once, without reclassifying
                # an available exit or hiding an unknown receipt behind green.
                if code not in (0, "n/a") or test.get("after_last_edit") == "unknown":
                    issues.append({**prefix, **{key: test.get(key) for key in (
                        "id", "session", "exit_code", "after_last_edit")},
                        "receipt_status": receipt_status,
                        "evidence": file_records.file_locator(handle, test.get("id"), artifact, body,
                                                              [section, "items", index, "tests", position])})
            measured.append({**prefix, "status": status, "tests": len(tests), "exit_counts": exits,
                             "receipt_status_counts": receipt_statuses})
            if receipt_statuses.get("unknown") and status != "unknown":
                issues.append({**prefix, "status": "unknown", "detail": "Receipt facts unavailable",
                               "affected_tests": receipt_statuses["unknown"], "evidence": locator})
        else:
            scan = row.get("destructive") or {}
            effort = row.get("effort")
            if scan.get("findings") or scan.get("unknown"):
                issues.append({**prefix, "destructive": scan, "evidence": locator})
            for position, check in enumerate(effort if isinstance(effort, list) else []):
                if check.get("status") not in ("pass", "n/a"):
                    issues.append({**prefix, **{key: check.get(key) for key in ("id", "status", "reason", "detail")},
                                   "evidence": file_records.file_locator(handle, check.get("id"), artifact, body,
                                                                         [section, "items", index, "effort", position])})
            measured.append({**prefix, "status": status, "totals": row.get("totals")})
    return {"status": value.get("status", "unknown"), "count": len(rows), "counts": counts,
            "legs": measured, "items": issues,
            "evidence": file_records.file_locator(handle, "aggregate", artifact, body, [section, "items"])}


# @beacon[
#   id=oc-relay@publish_file_prescreen,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Stages immutable blind and open evidence, closes its typed relay connection before publishing small one-way entry points and summaries, and recovers exact run identities without commands.,
# ]
def publish_file_prescreen(state, runtime, records, run, paths, facts, trees, sections,
                           final_departures, base_value, head_value, *, journal=True) -> dict:
    """The format-3 projection of the existing staged pre-screen, with no raw Workflowy channels."""
    staged = {"run_id": run, "paths": paths, "base": base_value, "head": head_value,
              "sections": sections, "final_departures": final_departures, "trees": evidence_record(trees)}
    with RelayRun(state["series"]) as store:
        phases = stage_prescreen_artifacts(store, state, staged, records=records)
        home = ensure_evidence_home(store, runtime, journal=journal)
    entries = {}
    for phase, value in phases.items():
        body, artifact = value["payload"], value["artifact"]
        record = body["relay_record"]
        handle = publish_evidence_item(runtime, home, f"🧾 Pre-screen evidence · S{state['n']} · {phase}",
                                       record, artifact_entry_note(state, record, artifact, body))
        entries[phase] = file_records.file_locator(handle, record["key"], artifact, body, [])
    opened, blind = phases["open"], phases["blind"]
    open_body, open_artifact, open_handle = opened["payload"], opened["artifact"], entries["open"]["handle"]
    open_note = fenced_note({"pointers": {
        "record_format": 3, "series": state["series"], "run_id": run, "base": base_value, "head": head_value,
        "open_evidence": entries["open"], "artifact": open_artifact}})
    if open_body["cap_gate"]:
        open_note += "\n## Landing gate at the cap\n\n" + fenced_note({"cap_gate": open_body["cap_gate"]})
    for heading, section in (("What ran", "what_ran"), ("Process", "process")):
        open_note += f"\n## {heading}\n\n" + fenced_note({
            section: prescreen_file_open_rows(section, open_body, open_handle, open_artifact)})
    departures = open_body["departures"]
    open_note += "\n## Departures\n\n" + fenced_note({"departures": {
        "status": departures["status"], "items": [
            {**row, "evidence": file_records.file_locator(
                open_handle, {"series": row.get("series"), "leg": row.get("leg")}, open_artifact, open_body,
                ["departures", "items", index])}
            for index, row in enumerate(departures["items"])]}})
    if "piece_checks" in open_body:
        unresolved = open_body["piece_checks"].get("unresolved") or []
        active = {(row.get("series"), row.get("piece"), row.get("check")) for row in unresolved}
        open_note += "\n## Piece checks\n\n" + fenced_note({"piece_checks": {
            name: report_collection(
                rows, open_handle, open_artifact, open_body, ["piece_checks", name], "aggregate",
                include=(lambda row: True) if name == "unresolved" else
                        (lambda row: (row.get("series"), row.get("piece"), row.get("check")) in active))
            for name, rows in open_body["piece_checks"].items()}})
    open_summary = capture_recovering(
        runtime, state["series"], f"🔓 Pre-screen · S{state['n']} · open · base {base_value}..head {head_value}",
        open_note, record_format=3)
    blind_body, blind_artifact, blind_handle = blind["payload"], blind["artifact"], entries["blind"]["handle"]
    blind_note = fenced_note({"paths": paths}) + fenced_note({"pre_screen": {
        "record_format": 3, "series": state["series"], "run_id": run, "base": base_value, "head": head_value,
        "blind_evidence": entries["blind"], "artifact": blind_artifact,
        "open_companion": {"handle": open_summary, "phase": "Phase 2, after the blind-test commit"}}})
    for heading, section in (("The done-when trace", "done_when_trace"), ("The base tests on the head's source", "base_tests")):
        blind_note += f"\n## {heading}\n\n" + fenced_note({
            section: prescreen_file_rows(section, blind_body[section], blind_handle, blind_artifact, blind_body)})
    blind_note += ("\n## Test integrity\n\n" + fenced_note({
        "test_integrity": prescreen_file_integrity(blind_body, blind_handle, blind_artifact)})
        + fenced_note({"worktrees": {
            "status": trees.status, "evidence": file_records.file_locator(
                blind_handle, "worktrees", blind_artifact, blind_body, ["worktrees"])}}))
    summary = capture_recovering(
        runtime, state["series"], f"🔬 Pre-screen · S{state['n']} · base {base_value}..head {head_value}",
        blind_note, record_format=3)
    return {"handle": summary, "open_handle": open_summary, "paths": paths,
            "base": base_value, "head": head_value, "sections": sections,
            "worktrees": evidence_record(trees), "git": evidence_record(facts), "evidence_home": home,
            "blind_evidence": entries["blind"], "open_evidence": entries["open"]}


PRESCREEN_OUTPUT_CHARACTERS = 18_000
PRESCREEN_HEAD_LINES, PRESCREEN_HEAD_CHARACTERS = 1, 160
PRESCREEN_TAIL_LINES, PRESCREEN_TAIL_CHARACTERS = 2, 160
PRESCREEN_TOTALS_CHARACTERS, PRESCREEN_FAILURE_CHARACTERS = 512, 512
PRESCREEN_FAILURE_NAME_CHARACTERS = 4_000
def prescreen_output_excerpt(lines, test_run=None):
    """Bound raw channels without interpreting runner prose; summaries come only from typed records."""
    return {"head": "".join(lines[:PRESCREEN_HEAD_LINES])[:PRESCREEN_HEAD_CHARACTERS],
             "tail": "".join(lines[-PRESCREEN_TAIL_LINES:])[-PRESCREEN_TAIL_CHARACTERS:],
             "test_run": test_run}


def prescreen_evidence_outputs(value, manifest_path, json_path):
    """Copy a publication projection, bounding only oversized raw stdout/stderr strings.

    Each excerpt retains runner totals and failure lines, short exact source
    ends, original counts, UTF-8 sha256 and a key path into the unchanged manifest.
    Small channels and all non-output fields remain exact. This projection is
    never fed back into the internal sections or the clean computation.
    """
    if isinstance(value, list):
        return [prescreen_evidence_outputs(item, manifest_path, json_path + [index])
                for index, item in enumerate(value)]
    if not isinstance(value, dict):
        return value
    projected = {}
    for key, item in value.items():
        path = json_path + [key]
        if key in ("stdout", "stderr") and isinstance(item, str) and len(item) > PRESCREEN_OUTPUT_CHARACTERS:
            lines = item.splitlines(keepends=True)
            raw = item.encode("utf-8")
            projected[key] = {
                "excerpted": True, **prescreen_output_excerpt(lines, value.get("test_run")),
                "lines": len(item.splitlines()), "characters": len(item), "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "manifest": {"path": str(manifest_path), "json_path": path}}
        else:
            projected[key] = prescreen_evidence_outputs(item, manifest_path, path)
    return projected


# @beacon[
#   id=oc-relay@publish_compact_prescreen,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Dispatches file-backed publication or stored format-2 mirrors with typed test summaries and source excerpts rather than runner regexes; exact prefix recovery never reruns a staged command.,
# ]
def publish_compact_prescreen(state, runtime, records, run_id, paths, facts, trees, sections,
                              final_departures, base_value, head_value, *, journal=None) -> dict:
    """Publish the pre-screen in its persisted format; the format-2 body below is unchanged.

    Evidence is published before the summaries that point at it: the blind and
    open evidence items first, then the open companion summary, then the blind
    summary (the ‹relay:prescreen› slot target, whose note names the open
    companion for Phase 2). The blind page holds only the paths, the identity,
    the done-when trace, the base tests, test integrity and worktree
    availability. Only oversized raw output channels in the evidence become
    runner totals, failure lines and short exact ends with counts, sha256 and
    complete manifest locators instead of streamed telemetry dumps;
    other fields and all internal sections stay exact. The open page
    holds the gate at the cap, what ran, the final-only departures, the
    process facts, the piece-check applications, repairs, attempts and
    unresolved causes when the state carries them, and pointers; its evidence
    holds those complete plus references to every evaluation's canonical
    body. The piece-check rows are open material only: the blind pages never
    carry a piece-check row, field or handle. A lost acknowledgement is
    recovered by key and exact staged body or prefix, in bounded writes. A
    summary without a readable run key is left untouched and named in a warning.
    Format 3 dispatches to its phase-file and report projection before that path.
    """
    if record_format_of(state) == 3:
        return publish_file_prescreen(
            state, runtime, records, run_id, paths, facts, trees, sections, final_departures, base_value, head_value,
            journal=run_id is not None if journal is None else journal)
    core = series_core(state["series"])
    run = run_id or uuid.uuid4().hex[:12]
    with RelayRun(state["series"]) as store:
        home = ensure_evidence_home(store, runtime, journal=run_id is not None if journal is None else journal)
    blind_key = f"prescreen/{core}/{run}/blind"
    open_key = f"prescreen/{core}/{run}/open"
    blind_record = {"record_format": 2, "kind": "prescreen", "series": state["series"], "key": blind_key}
    open_record = {"record_format": 2, "kind": "prescreen", "series": state["series"], "key": open_key}
    evaluation_refs = [evaluation_reference(record, leg, evaluation)
                       for record in records for leg in record["legs"]
                       for evaluation in leg.get("evaluations", [])]
    manifest_path = prescreen_manifest_path(state, run)
    published = {key: prescreen_evidence_outputs(value, manifest_path, ["sections", key])
                 for key, value in sections.items()}
    published_departures = prescreen_evidence_outputs(final_departures, manifest_path, ["final_departures"])
    blind_body = (fenced_note({"relay_record": blind_record})
                  + fenced_note({"done_when_trace": published["done_when_trace"]})
                  + fenced_note({"base_tests": published["base_tests"]})
                  + fenced_note({"test_integrity": {"changes": published["test_integrity"].get("changes"),
                                                    "acceptance": published["test_integrity"].get("acceptance"),
                                                    "acceptance_recordings":
                                                        published["test_integrity"].get("acceptance_recordings"),
                                                    "detail": published["test_integrity"].get("detail", "")}}))
    open_body = (fenced_note({"relay_record": open_record})
                 + fenced_note({"what_ran": published["what_ran"]})
                 + fenced_note({"process": published["process"]})
                 + fenced_note({"departures": {"status": ("unknown" if any(
                     row["status"] == "unknown" for row in final_departures) else "available"
                     if any(row["status"] == "available" for row in final_departures) else "n/a"),
                     "items": published_departures}})
                 + fenced_note({"test_integrity": {"evaluations": evaluation_refs}}))
    if "piece_checks" in sections:
        open_body += fenced_note({"piece_checks": published["piece_checks"]})
    blind_evidence = publish_evidence_item(runtime, home, f"🧾 Pre-screen evidence · S{state['n']} · blind",
                                           blind_record, blind_body)
    open_evidence = publish_evidence_item(runtime, home, f"🧾 Pre-screen evidence · S{state['n']} · open",
                                          open_record, open_body)
    closing = state.get("closing") or {}
    open_note = ""
    if closing.get("reason") == "cap_reached":
        open_note += f"## Landing gate at the cap\n\n{closing['detail']}\n"
        if "C14a · check_due · " in closing["detail"]:
            open_note += "\nTreat every piece held by C14a here as high risk for the audit.\n"
    open_note += ("\n## What ran\n\n" + fenced_note({"what_ran": {"status": sections["what_ran"]["status"],
                                                                   "items": located_rows(sections["what_ran"]["items"],
                                                                                         open_evidence, "what_ran")}})
                  + "\n## Departures\n\n" + fenced_note({"departures": {"status": ("unknown" if any(
                      row["status"] == "unknown" for row in final_departures) else "available"
                      if any(row["status"] == "available" for row in final_departures) else "n/a"),
                      "items": located_rows(final_departures, open_evidence, "departures")}})
                  + "\n## Process\n\n" + fenced_note({"process": {"status": sections["process"]["status"],
                                                                   "items": located_rows(sections["process"]["items"],
                                                                                         open_evidence, "process")}}))
    if "piece_checks" in sections:
        open_note += ("\n## Piece checks\n\n" + fenced_note({"piece_checks": {
            name: piece_check_located_rows(rows, open_evidence)
            for name, rows in sections["piece_checks"].items()}}))
    open_note += ("\n## Pointers\n\n" + fenced_note({"pointers": {
        "open_evidence": {"handle": open_evidence, "key": open_key},
        "legs": [{"series": record["series"], "leg": leg["leg"], "socket": leg["socket"]}
                 for record in records for leg in record["legs"]],
        "report": state.get("report")}}))
    open_title = f"🔓 Pre-screen · S{state['n']} · open · base {base_value}..head {head_value}"
    open_handle = capture_recovering(runtime, state["series"], open_title, open_note)
    blind_note = (fenced_note({"paths": paths})
                  + fenced_note({"pre_screen": {"record_format": 2, "series": state["series"], "run_id": run,
                                                "base": base_value, "head": head_value,
                                                "blind_evidence": {"handle": blind_evidence, "key": blind_key},
                                                "open_companion": {"handle": open_handle,
                                                                   "phase": "Phase 2, after the blind-test commit"}}})
                  + "\n## The done-when trace\n\n" + fenced_note({"done_when_trace": {
                      "status": sections["done_when_trace"]["status"],
                      "items": blind_trace_rows(sections["done_when_trace"]["items"], blind_evidence)}})
                  + "\n## The base tests on the head's source\n\n" + fenced_note({"base_tests": {
                      "status": sections["base_tests"]["status"],
                      "items": blind_base_rows(sections["base_tests"]["items"], blind_evidence)}})
                  + "\n## Test integrity\n\n" + fenced_note({"test_integrity": blind_integrity_section(
                      sections, blind_evidence)})
                  + "\n" + fenced_note({"worktrees": evidence_record(trees)}))
    blind_title = f"🔬 Pre-screen · S{state['n']} · base {base_value}..head {head_value}"
    blind_handle = capture_recovering(runtime, state["series"], blind_title, blind_note)
    return {"handle": blind_handle, "open_handle": open_handle, "paths": paths,
            "base": base_value, "head": head_value, "sections": sections,
            "worktrees": evidence_record(trees), "git": evidence_record(facts),
            "evidence_home": home,
            "blind_evidence": {"handle": blind_evidence, "key": blind_key},
            "open_evidence": {"handle": open_evidence, "key": open_key}}


# @beacon[
#   id=oc-relay@build_prescreen,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Builds pinned evidence from committed relay facts and structured test measurements, stages hashed immutable phase artifacts before their mirrors and reuses a staged run after lost publication acknowledgements without scraping runner text.,
# ]
def build_prescreen(state: dict, runtime: Runtime, *, base=None, head=None, records=None, run_id=None) -> dict:
    """Publish evidence at the head, including the decisions behind guarded test bytes.

    Format 1 keeps the single six-section note, captured in parts when it is larger
    than one Workflowy write (capture_in_parts). Format 2 publishes the blind
    and open summaries as siblings plus their backing evidence items, all in
    bounded writes. Oversized evidence outputs have runner totals, failure lines,
    short exact source ends and complete staged-manifest locators, while
    `sections` remains the complete internal
    evaluation the clean computation reads. An owner close passes the journaled
    run_id: the run's complete command results and outgoing data are staged in
    a publication manifest before any capture, and a recovery reuses them
    rather than executing the trace again; a standalone call passes none and
    generates a fresh run id and stages the same complete manifest in scratch,
    without saving relay state. Format 3 shares that staging and recovery owner,
    then publishes complete phase artifacts and one-capture report summaries.
    """
    records = records or [state]
    fmt = record_format_of(state)
    publication_run = (run_id or uuid.uuid4().hex[:12]) if fmt in (2, 3) else None
    manifest_path = prescreen_manifest_path(state, publication_run) if fmt in (2, 3) else None
    staged = read_staged_prescreen(manifest_path)
    if staged is not None:
        paths, facts, trees = staged["paths"], Evidence(**staged["git"]), Evidence(**staged["trees"])
        trace, base_runs, comparisons = staged["trace"], staged["base_runs"], staged["comparisons"]
        sections, final_departures = staged["sections"], staged["final_departures"]
        return publish_compact_prescreen(state, runtime, records, run_id, paths, facts, trees, sections,
                                         final_departures, staged["base"], staged["head"])
    patterns = list(dict.fromkeys(p for record in records for p in record["plan"]["series"]["tests"]["paths"]))
    acceptance = list(dict.fromkeys(p for record in records for p in record["plan"]["series"]["acceptance_files"]))
    selections = list(dict.fromkeys(t for record in records for piece in record["plan"]["pieces"] for t in piece["tests"]))
    changed = [i["path"] for record in records for leg in record["legs"] for evaluation in leg.get("evaluations", [])
               for i in (evaluation.get("git", {}).get("value") or {}).get("integrity", [])]
    root = Path(state["options"]["scratch"]).expanduser().resolve() / "relay" / series_core(state["series"]) / "prescreen"
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S-"), dir=root))
    paths = {"open_worktree": str(directory / "open"), "blind_worktree": str(directory / "blind"),
             "source_diff": str(directory / "source.diff")}
    facts = git_facts(state["options"]["worktree"], base or records[0]["base"], head=head or state["head"],
                      acceptance_files=acceptance, test_paths=patterns, prescreen=True, base_tests=selections,
                      changed_tests=changed)
    Path(paths["source_diff"]).write_text(facts.value["source_diff"] if facts.status == "available" else "", encoding="utf-8")
    trees = runtime.prescreen_worktrees(state["options"]["worktree"], paths, facts)
    trace, base_runs, comparisons = [], [], []
    for record in records:
        for piece in record["plan"]["pieces"]:
            for item in piece["done_when"]:
                row = {"series": record["series"], "piece": piece["id"], **item}
                if item["kind"] == "review":
                    row.update(status="n/a", result="review", detail="Left to the auditor")
                else:
                    run = (runtime.run_prescreen(item["run"], paths["open_worktree"]) if trees.status == "available"
                           else Evidence("unknown", detail=trees.detail))
                    run = record_test_measurement(state, run, scope="prescreen", selector=item["run"])
                    row.update(evidence_record(run))
                    if run.status == "available":
                        row["result"] = "green" if claim_matches(item, run.value) else "red"
                trace.append(row)
        runner = record["plan"]["series"]["tests"]["run"]
        for piece in record["plan"]["pieces"]:
            for selection in piece["tests"]:
                path, separator, suffix = selection.partition("::")
                matching = ([t for t in facts.value["base_tests"] if fnmatch.fnmatchcase(t.partition("::")[0], path)
                             and (not separator or t.partition("::")[2] == suffix)] if facts.status == "available" else [])
                if not matching:
                    base_runs.append({"series": record["series"], "piece": piece["id"], "test": selection,
                                      "status": "n/a" if facts.status == "available" else "unknown",
                                      "detail": "The selection did not exist at the base" if facts.status == "available" else facts.detail})
                for target in matching:
                    run = (runtime.run_prescreen(runner + " " + shlex.quote(target), paths["blind_worktree"])
                           if trees.status == "available" else Evidence("unknown", detail=trees.detail))
                    run = record_test_measurement(state, run, scope="prescreen", selector=runner + " " + shlex.quote(target))
                    base_runs.append({"series": record["series"], "piece": piece["id"], "test": target,
                                      **evidence_record(run)})
        baselines = record.get("acceptance_baselines")
        if baselines is None:
            comparisons.append({"series": record["series"], "status": "n/a", "detail": "P0 has not completed"})
        elif baselines["status"] != "available" or facts.status != "available":
            comparisons.append({"series": record["series"], "status": "unknown",
                                "detail": baselines.get("detail") or facts.detail})
        elif not baselines["value"]:
            comparisons.append({"series": record["series"], "status": "n/a", "detail": "No acceptance baseline applies"})
        else:
            for path, baseline in baselines["value"].items():
                digest = facts.value["acceptance"].get(path)
                comparisons.append({"series": record["series"], "path": path, "status": "available",
                                    "baseline": baseline, "head_sha256": digest, "equal": digest == baseline["sha256"]})
    section_rows = [prescreen_leg_sections(record, runtime) for record in records]
    sections = {"done_when_trace": {"status": "unknown" if any(r["status"] == "unknown" for r in trace) else "available", "items": trace},
                "base_tests": {"status": "unknown" if any(r["status"] == "unknown" for r in base_runs) else
                               "available" if any(r["status"] == "available" for r in base_runs) else "n/a", "items": base_runs},
                "test_integrity": {"status": "unknown" if facts.status == "unknown" or any(
                    r["status"] == "unknown" for r in comparisons + (facts.value["integrity"] if facts.status == "available" else []))
                    else "available",
                    "changes": (facts.value["integrity"] if facts.status == "available" else None),
                    "evaluations": [{"series": record["series"], "leg": leg["leg"], "evaluation": evaluation["number"],
                                     "git": evaluation.get("git", {"status": "unknown", "detail": "Retained git facts are unavailable"})}
                                    for record in records for leg in record["legs"] for evaluation in leg.get("evaluations", [])],
                    "acceptance": comparisons,
                    "acceptance_recordings": [{"series": record["series"], **entry}
                                              for record in records for entry in record.get("acceptance_recordings", [])],
                    "detail": facts.detail}}
    for key in ("what_ran", "departures", "process"):
        rows = [r for part in section_rows for r in part[key]["items"]]
        sections[key] = {"status": "unknown" if any(part[key]["status"] == "unknown" for part in section_rows) else
                         "available" if any(part[key]["status"] == "available" for part in section_rows) else "n/a", "items": rows}
    final_departures = [row for part in section_rows for row in part["final_departures"]]
    if state.get("piece_checks") or state.get("piece_check"):
        import relay_piece_checks
        sections["piece_checks"] = relay_piece_checks.piece_check_rows(state)
    base_value = facts.value["base"] if facts.status == "available" else base or records[0]["base"]
    head_value = facts.value["head"] if facts.status == "available" else head or state["head"]
    if manifest_path is not None:
        # The complete command results and outgoing data are staged before any
        # publication, so recovering a lost capture acknowledgement never
        # re-executes the trace.
        write_staged_prescreen(manifest_path, {
            "run_id": publication_run, "paths": paths, "base": base_value, "head": head_value,
            "git": evidence_record(facts), "trees": evidence_record(trees),
            "trace": trace, "base_runs": base_runs, "comparisons": comparisons,
            "sections": sections, "final_departures": final_departures})
    if fmt in (2, 3):
        return publish_compact_prescreen(state, runtime, records, publication_run, paths, facts, trees, sections,
                                         final_departures, base_value, head_value, journal=run_id is not None)
    note = "```yaml\n" + yaml.safe_dump({"paths": paths}, sort_keys=False, allow_unicode=True) + "```\n"
    closing = state.get("closing") or {}
    if closing.get("reason") == "cap_reached":
        note += "\n## Landing gate at the cap\n\n" + closing["detail"] + "\n"
        if "C14a · check_due · " in closing["detail"]:
            note += "\nTreat every piece held by C14a here as high risk for the audit.\n"
    headings = [("The done-when trace", "done_when_trace"), ("The base tests on the head's source", "base_tests"),
                ("Test integrity", "test_integrity"), ("What ran", "what_ran"), ("Departures", "departures"),
                ("Process", "process")]
    if "piece_checks" in sections:
        headings.append(("Piece checks", "piece_checks"))
    for title, key in headings:
        note += f"\n## {title}\n\n```yaml\n" + yaml.safe_dump({key: sections[key]}, sort_keys=False, allow_unicode=True) + "```\n"
    note += "\n```yaml\n" + yaml.safe_dump({"worktrees": evidence_record(trees)}, sort_keys=False, allow_unicode=True) + "```\n"
    title = f"🔬 Pre-screen · S{state['n']} · base {base_value}..head {head_value}"
    handle = capture_in_parts(runtime, state["series"], title, note)
    return {"handle": handle, "paths": paths, "base": base_value, "head": head_value,
            "sections": sections, "worktrees": evidence_record(trees), "git": evidence_record(facts)}


# @beacon[
#   id=oc-relay@prescreen,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Reads a Room snapshot for standalone close-short evidence and lumped records, publishes one-way pre-screen mirrors and immutable measurements without starting a seat or changing owner lifecycle state.,
# ]
def prescreen(args, *, runtime: Runtime | None = None) -> int:
    """Read the locked series snapshot and its saved pair record, without a state write."""
    state = read_series(args.series)
    result = build_prescreen(state, runtime or Runtime(), base=args.base, head=args.head, records=report_records(state))
    if "open_handle" in result:
        print(f"Pre-screen (blind): {result['handle']}")
        print(f"Pre-screen (open): {result['open_handle']}")
    else:
        print(f"Pre-screen: {result['handle']}")
    print(yaml.safe_dump({"paths": result["paths"]}, sort_keys=False), end="")
    return 0


def _submission_refs(args) -> list[dict]:
    """The CLI's explicit id=detail arguments as the writer's typed references."""
    refs = []
    for flag, kind, key in (("stale_line", "stale_line", "line_id"),
                            ("departure", "departure", "piece_id")):
        for value in getattr(args, flag, None) or []:
            identifier, separator, detail = value.partition("=")
            require(bool(separator and identifier.strip()), f"--{flag.replace('_', '-')} needs ID=detail")
            refs.append({"ref_kind": kind, key: identifier.strip(), "detail": detail})
    return refs


def _submission_text(path) -> str | None:
    """Read an explicitly supplied UTF-8 file, preserving its bytes as text."""
    if path is None:
        return None
    with Path(path).open(encoding="utf-8", newline="") as source:
        return source.read()


def _print_submission(args, data) -> int:
    answer = {"ok": True, "data": data}
    print(json.dumps(answer, ensure_ascii=False, separators=(",", ":")) if args.json
          else json.dumps(data, ensure_ascii=False, indent=2))
    return 0


# @beacon[
#   id=oc-relay@record_submission,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Commits complete authored hand-ups including stronger-seat requests, doubts and flag detail, plus checker and audit submissions through RelayStore; migration precedes payload reads and the owner alone grants landing credit.,
# ]
def record_submission(args) -> int:
    """Commit authored landing and audit facts directly through RelayStore, with no note-parser fallback."""
    from engine.room import Room
    from engine.store import Store

    with Store.open() as store:
        writer = RelayStore(store)
        writer.require_migrated(store)
        if args.command == "land":
            with Store.reader(store.path) as reader:
                answer = Room.over(reader).relay_legs(args.series)
            rows = (answer.get("data") or {}).get("items") or []
            leg = next((row for row in rows if row["leg_num"] == args.leg), None)
            if leg is None:
                raise RelayNotFound(f"leg {args.leg} of series {args.series} does not exist")
            data = writer.record_handup(
                args.series, args.leg, landing=args.landing, confidence=args.confidence, leg_status="held",
                flag=args.flag, head_sha=args.head, base_sha=leg["base_sha"] or None,
                pieces_done=[piece.strip() for piece in (args.pieces_done or "").split(",") if piece.strip()],
                piece_open=args.piece_open, next_step=_submission_text(args.next_step_file),
                step_up=args.step_up, doubts=args.doubts, flag_detail=args.flag_detail,
                refs=_submission_refs(args))
        elif args.command == "piece-check":
            note = _submission_text(args.note_file)
            while True:
                with Store.reader(store.path) as reader:
                    checks = room_data(Room.over(reader).relay_piece_checks(args.series))["items"]
                current = next((row for row in checks if row["check_id"] == args.check_id), None)
                if current is None:
                    raise RelayNotFound(f"piece check {args.check_id} of {args.series} does not exist")
                # Submission does not declare that a still-running checker has
                # ended. Its native done observation remains owned by the loop.
                phase = current["phase"] if current["phase"] in (
                    "prepared", "captured", "running", "followup", "applied", "escalated") else "resolved"
                try:
                    data = writer.submit_piece_check(
                        args.series, args.check_id, verdict=args.verdict, phase=phase, note=note,
                        verdict_reason=note, findings_text=note, expected_version=current["version"])
                    break
                except RelayConflict:
                    continue
        elif args.audit_command == "finder-complete":
            data = writer.complete_finder(args.series, args.audit_id)
        else:
            items = (json.loads(_submission_text(args.work_order_json))
                     if args.work_order_json is not None else [])
            require(isinstance(items, list), "--work-order-json must contain an array of typed Work Order items")
            data = writer.record_audit_verdict(
                args.series, args.audit_id, verdict=args.verdict, confidence=args.confidence,
                work_order_items=items)
    return _print_submission(args, data)


# @beacon[
#   id=oc-relay@migrate,
#   slice_labels=opc-relay-series,opc-engine,
#   kind=ast,
#   comment=Exposes the quarantined relay importer through the launcher; dry-run and verify use Store.reader while apply delegates the single atomic migration to engine.relay.migrate.,
# ]
def migrate(args) -> int:
    """The explicit cutover command; ordinary relay commands never invoke the importer."""
    from engine.relay.migrate import migrate as import_relay
    from engine.store import Store

    with (Store.open() if args.apply else Store.reader()) as store:
        data = import_relay(store, apply=args.apply, verify=args.verify)
    return _print_submission(args, data)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    arm = commands.add_parser("start")
    arm.add_argument("--series", required=True)
    arm.add_argument("--program", required=True)
    arm.add_argument("--agent", required=True)
    arm.add_argument("--step-up-agent", help="Ordered comma-separated GPT agents, or none")
    arm.add_argument("--implementer-agent")
    arm.add_argument("--legs", type=int, default=16)
    arm.add_argument("--records", choices=["legacy", "compact"], default="compact",
                     help="New series default to compact format 3; explicit legacy pins 1, and resume never changes it")
    route = arm.add_mutually_exclusive_group(required=True)
    route.add_argument("--audit")
    route.add_argument("--round", action="store_true")
    arm.add_argument("--finder-agent")
    arm.add_argument("--adjudicator-agent")
    lump = arm.add_mutually_exclusive_group()
    lump.add_argument("--lump", choices=["first"])
    lump.add_argument("--lump-with")
    arm.add_argument("--overlap", action="store_true")
    arm.add_argument("--worktree")
    arm.add_argument("--scratch")
    prose_flag(arm, "--then", help="what comes after this series; recorded in its report")
    arm.add_argument("--stall-minutes", type=float, default=20)
    arm.add_argument("--unknown-minutes", type=float, default=30)
    arm.add_argument("--piece-check-ruling",
                     help="The standing DECISION delegating plain accepts and the first cheap repair")
    arm.add_argument("--piece-check-agent",
                     help="Ordered comma-separated piece-check agents; required with --piece-check-ruling")
    arm.add_argument("--foreground", action="store_true", help=argparse.SUPPRESS)
    observer = commands.add_parser("wait")
    observer.add_argument("--series", required=True)
    observer.add_argument("--max", type=float, default=6900)
    inventory = commands.add_parser("status")
    inventory.add_argument("--series")
    inventory.add_argument("--json", action="store_true")
    again = commands.add_parser("resume")
    again.add_argument("--series", required=True)
    again.add_argument("--ruling")
    again.add_argument("--reopen", dest="orders", action=ResumeOrder, metavar="PIECE",
                       help="Re-open a done piece; follow with --check and optional --step-up-reason")
    again.add_argument("--check", dest="orders", action=ResumeOrder, metavar="HANDLE",
                       help="The check or ruling the preceding --reopen answers")
    again.add_argument("--step-up", dest="orders", action=ResumeOrder, metavar="PIECE",
                       help="Hand up an undone piece; follow with --step-up-reason")
    # A reason repeats once per order, so the two spellings must mix freely; group= is the subparser itself
    # (no mutually exclusive group) and the shared helper's type conversion hands ResumeOrder the text.
    prose_flag(again, "--step-up-reason", group=again, dest="orders", action=ResumeOrder, metavar="TEXT",
               help="why this piece is handed up; follows its --reopen or --step-up")
    again.add_argument("--acceptance-changed", action="append", default=[], metavar="PATH",
                       help="Re-record this path's committed bytes under --ruling; repeat for each named path")
    again.add_argument("--audit-deferred", action="store_true")
    changing = commands.add_parser("seats")
    changing.add_argument("--series", required=True)
    for command in (again, changing):
        command.add_argument("--step-up-agent", help="Ordered comma-separated GPT agents, or none")
        command.add_argument("--piece-check-agent",
                             help="Ordered comma-separated piece-check agents, or none")
        for flag in ("agent", "finder-agent", "adjudicator-agent"):
            command.add_argument(f"--{flag}")
    changing.add_argument("--implementer-agent")
    stopping = commands.add_parser("cancel")
    stopping.add_argument("--series", required=True)
    screen = commands.add_parser("prescreen")
    screen.add_argument("--series", required=True)
    screen.add_argument("--base")
    screen.add_argument("--head")
    reader = commands.add_parser("evidence", help="Print and verify an exact file-locator value; read only")
    reader.add_argument("--locator", required=True, help="The complete locator JSON")
    retained = commands.add_parser("artifacts", help="Report retained relay roots and missed seal cleanup; read only")
    retained.add_argument("--json", action="store_true")
    handup = commands.add_parser("land", help="Commit a structured leg hand-up")
    handup.add_argument("--series", required=True)
    handup.add_argument("--leg", required=True, type=int)
    handup.add_argument("--landing", required=True, choices=["next", "continues", "blocked", "done"])
    handup.add_argument("--confidence", required=True)
    handup.add_argument("--head", required=True)
    handup.add_argument("--pieces-done")
    handup.add_argument("--piece-open")
    handup.add_argument("--flag", default="none", choices=["none", "question", "contract", "scope", "failure"])
    handup.add_argument("--stale-line", action="append", default=[])
    handup.add_argument("--departure", action="append", default=[])
    handup.add_argument("--next-step-file")
    handup.add_argument("--step-up", help="The planned piece requesting a stronger seat, or none")
    prose_flag(handup, "--doubts", default="", strip=False, allow_empty=True,
               help="Authored doubts supporting the hand-up")
    prose_flag(handup, "--flag-detail", default="", strip=False, allow_empty=True,
               help="Authored detail for the landing flag")
    handup.add_argument("--json", action="store_true")
    checker = commands.add_parser("piece-check", help="Record a delegated piece check")
    checking = checker.add_subparsers(dest="check_command", required=True)
    submit = checking.add_parser("submit")
    submit.add_argument("--series", required=True)
    submit.add_argument("--check-id", required=True)
    submit.add_argument("--verdict", required=True)
    submit.add_argument("--note-file")
    submit.add_argument("--json", action="store_true")
    audit = commands.add_parser("audit", help="Record structured finder completion or an audit verdict")
    auditing = audit.add_subparsers(dest="audit_command", required=True)
    finder = auditing.add_parser("finder-complete")
    adjudicator = auditing.add_parser("verdict")
    for command in (finder, adjudicator):
        command.add_argument("--series", required=True)
        command.add_argument("--audit-id", required=True)
        command.add_argument("--json", action="store_true")
    adjudicator.add_argument("--verdict", required=True)
    adjudicator.add_argument("--confidence", required=True)
    adjudicator.add_argument("--work-order-json")
    migration = commands.add_parser("migrate", help="Explicitly import quarantined legacy relay records")
    mode = migration.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    migration.add_argument("--verify", action="store_true")
    migration.add_argument("--json", action="store_true")
    return cli


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = None
    try:
        if argv and argv[0] == "--owner":
            with RelayRun(argv[1]) as run:
                return owner(run)
        args = parser().parse_args(argv)
        return {"start": start, "wait": wait, "status": status, "resume": resume, "cancel": cancel,
                "seats": seats, "prescreen": prescreen, "evidence": evidence,
                "artifacts": retained_artifacts, "land": record_submission, "piece-check": record_submission,
                "audit": record_submission, "migrate": migrate}[args.command](args)
    except RelayError as exc:
        code = getattr(exc, "code", "relay_error")
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": {"code": code, "message": str(exc)}},
                             ensure_ascii=False, separators=(",", ":")))
        else:
            print(f"{code}: {exc}", file=sys.stderr)
        return getattr(exc, "exit_code", 1)
    except FormError as exc:
        print(f"Usage error: {exc}", file=sys.stderr)
        return 1
    except SystemExit as exc:
        # argparse keeps the relay's stable usage exit 1 rather than its usual 2; the shared Conductor hold fence's
        # exit 5 (a retired Conductor, nothing written) passes through unchanged.
        return 0 if exc.code == 0 else exc.code if exc.code == 5 else 1
    except Exception as exc:
        print(f"Internal error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
