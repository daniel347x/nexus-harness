#!/usr/bin/env python3
"""the series relay; not the proxy's relay marker (`oc_relay_marker`).

The standing prompt's sha256 is the hex digest of its note's UTF-8 bytes,
exactly as the Workflowy API returns them: no newline or whitespace normalization.
YAML fences are extracted as text, then parsed only with yaml.safe_load.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

import yaml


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
#   comment=Parses the locked piece plan with safe YAML and validates expectations and the after graph.,
# ]
def parse_piece_block(note: str) -> dict:
    """Read §6.1, including typed expectations and the acyclic after graph."""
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


def parse_leg_header(note: str) -> dict:
    block, _ = yaml_form(note, "series_leg")
    keys(block, ("session_role", "series_leg"), "Leg header")
    header = block["series_leg"]
    keys(header, HEADER_KEYS, "series_leg")
    require(header["role"] in ROLES, "Invalid leg role")
    require(block["session_role"] == ROLES[header["role"]], "session_role does not match series_leg.role")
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


def leg_note(header: dict, addenda: list[dict]) -> str:
    prompt, clause = header["standing_prompt"]["ap"], header["clause"]
    note = leg_header_text(header)
    note += (f"\nRead the standing prompt {prompt} whole, then the addenda below, newest last, then land as "
             f"worker clause LEG IN A SERIES {clause} says; read it whole now.\n")
    for previous in addenda:
        note += f"\n### Leg {previous['leg']} addendum\n\n{previous['text']}"
        if not note.endswith("\n"):
            note += "\n"
    return note


def open_piece(value: str, pieces: list[dict]) -> str:
    """piece_open starts with its id and may carry the within-piece stop in prose."""
    if not value:
        return ""
    for pid in sorted((p["id"] for p in pieces), key=len, reverse=True):
        if value == pid or (value.startswith(pid) and value[len(pid)] in " \t\n:·—-"):
            return pid
    return value.split()[0].rstrip(":")


# @beacon[
#   id=oc-relay@parse_addendum,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Parses only the newest Result addendum and checks its required fields and caps.,
# ]
def parse_addendum(note: str) -> tuple[dict, str]:
    """Read only this leg's newest Result, never an addendum carried in its prompt."""
    import oc_socket_wait
    marker = oc_socket_wait.landed(note)
    require(marker is not None and marker[0] == "Result", "The newest marker must be ## Result")
    own = "\n".join(note.splitlines()[marker[1] + 1:])
    block, fence = yaml_form(own, "addendum")
    require(len(fence.text.rstrip("\r\n")) <= 1500, "The addendum block exceeds 1,500 characters")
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
    return value, fence.text.rstrip("\r\n")


def validate_claims(addendum: dict, header: dict, pieces: list[dict], done: set[str]) -> None:
    ids = {p["id"] for p in pieces}
    claimed = set(addendum["pieces_done"])
    opened = open_piece(addendum["piece_open"], pieces)
    if opened:
        claimed.add(opened)
    require(claimed <= set(header["pieces"]), "Claim only your header's pieces")
    require(claimed <= ids, "A claim names an unknown piece")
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
    return pid in blocked or any(depends_on(dep, blocked, pieces) for dep in by_id[pid]["after"])


# @beacon[
#   id=oc-relay@next_seat,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Selects the next seat and its ordered piece run across frontier and pending hand-up boundaries.,
# ]
def next_seat(pieces: list[dict], done: set[str], *, previous: dict | None = None,
              addendum: dict | None = None, pending: dict[str, str] | None = None,
              step_up_available: bool = True) -> dict | None:
    """§6.2's piece run and §6.4's next-seat rule, with no process or I/O."""
    pending = dict(pending or {})
    undone = [p for p in pieces if p["id"] not in done]
    if not undone:
        return None
    by_id = {p["id"]: p for p in pieces}
    if previous and addendum and previous.get("step_up") and addendum["landing"] == "continues":
        pid = previous["step_up"]["piece"]
        if pid not in done:
            return {"role": "step-up implementer", "pieces": [pid], "step_up": previous["step_up"]}
    ready = [pid for pid in pending if pid not in done and set(by_id[pid]["after"]) <= done]
    if ready and step_up_available:
        pid = ready[0]
        return {"role": "step-up implementer", "pieces": [pid], "step_up": {"piece": pid, "reason": pending[pid]}}
    start = None
    if addendum and addendum["landing"] == "continues":
        start = open_piece(addendum["piece_open"], pieces)
    candidates = [p for p in undone if not depends_on(p["id"], set(pending), pieces)] if not step_up_available else undone
    if not candidates:
        return {"role": "step-up implementer", "pieces": [], "step_up": None}
    first = by_id[start] if start and any(p["id"] == start for p in candidates) else candidates[0]
    role = piece_role(first, pending)
    if role == "step-up implementer":
        return {"role": role, "pieces": [first["id"]],
                "step_up": {"piece": first["id"], "reason": pending[first["id"]]}}
    run = []
    begin = candidates.index(first)
    for piece in candidates[begin:]:
        if piece_role(piece, pending) != role or depends_on(piece["id"], set(pending) - done, pieces):
            break
        run.append(piece["id"])
    return {"role": role, "pieces": run, "step_up": None}
