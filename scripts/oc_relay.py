#!/usr/bin/env python3
"""the series relay; not the proxy's relay marker (`oc_relay_marker`).

The standing prompt's sha256 is the hex digest of its note's UTF-8 bytes,
exactly as the Workflowy API returns them: no newline or whitespace normalization.
YAML fences are extracted as text, then parsed only with yaml.safe_load.
"""
from __future__ import annotations

import hashlib
import fnmatch
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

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

    def record(self) -> dict:
        return {"id": self.id, "status": self.status, "reason": self.reason, "detail": self.detail, "data": self.data}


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


def git_facts(worktree: str | Path, previous_head: str | None) -> Evidence:
    """One git read seam for R2's row F: committed head, tree, push and delta."""
    def git(*args, check=True):
        result = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True)
        if check and result.returncode:
            raise OSError(result.stderr.strip() or f"git {args[0]} exited {result.returncode}")
        return result
    try:
        git("rev-parse", "--is-inside-work-tree")
        head_result = git("rev-parse", "--verify", "HEAD", check=False)
        if head_result.returncode:
            return known({"base": previous_head, "head": None, "tree": None, "pushed": None,
                          "files": [], "diff_stat": "", "empty": True})
        head = head_result.stdout.strip()
        tree = git("rev-parse", "HEAD^{tree}").stdout.strip()
        args = [previous_head, head] if previous_head else ["--root", head]
        if previous_head:
            files = git("diff", "--name-only", "-z", *args).stdout.split("\0")
            stat = git("diff", "--stat", *args).stdout.strip()
        else:
            files = git("diff-tree", "--no-commit-id", "--name-only", "-r", "-z", *args).stdout.split("\0")
            stat = git("show", "--format=", "--stat", head).stdout.strip()
        files = [path for path in files if path]
        pushed = git("rev-list", "--count", "HEAD", "--not", "--remotes").stdout.strip() == "0"
        return known({"base": previous_head, "head": head, "tree": tree, "pushed": pushed,
                      "files": files, "diff_stat": stat, "empty": not files})
    except (OSError, ValueError) as exc:
        return Evidence("unknown", detail=f"Git read failed: {exc}")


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
    import oc_socket_wait
    if missing := unavailable("L1", ctx.note):
        return missing
    marker = oc_socket_wait.landed(ctx.note.value)
    return Check("L1", "pass") if marker and marker[0] == "Result" else Check(
        "L1", "stop", "crashed", "The newest socket marker is not ## Result")


def back(check: str, detail: str) -> Check:
    # Replaced by R2's resume owner, in one place.
    return Check(check, "stop", "not_built: BACK", detail)


def row_l2(ctx: Landing) -> Check:
    if missing := unavailable("L2", ctx.note):
        return missing
    try:
        ctx.addendum, ctx.raw_addendum = parse_addendum(ctx.note.value)
        validate_claims(ctx.addendum, ctx.header, ctx.plan["pieces"], ctx.done)
    except FormError as exc:
        return back("L2", str(exc))
    if missing := unavailable("L2", ctx.title):
        return missing
    return Check("L2", "pass") if result_title(ctx.title.value) else back("L2", "Title is outside RESULT grammar")


def row_c1(ctx: Landing) -> Check:
    if missing := unavailable("C1", ctx.prompt):
        return missing
    if prompt_sha256(ctx.prompt.value) != ctx.header["standing_prompt"]["sha256"]:
        return Check("C1", "stop", "check_failed: prompt_changed", "The standing prompt's UTF-8 sha256 changed")
    return Check("C1", "pass")


def binding_ids(ctx: Landing, field: str) -> list[str]:
    lines = standing_lines(ctx.prompt.value)
    return [sid for entry in ctx.addendum[field] for sid in re.findall(r"\bS\d+\b", entry)
            if lines.get(sid, {}).get("binding")]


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


def row_c5(ctx: Landing) -> Check:
    if missing := unavailable("C5", ctx.git):
        return missing
    if not ctx.addendum:
        return Check("C5", "unknown", detail="The addendum could not be read")
    facts = ctx.git.value
    if not facts["head"]:
        return back("C5", "No head commit")
    if ctx.plan["series"]["push"] == "required" and not facts["pushed"]:
        return back("C5", "The head is not pushed")
    if facts["empty"] and ctx.addendum["landing"] != "blocked":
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
    target = next(p for p in ctx.plan["pieces"] if p["id"] == pid)
    ready = pid == open_piece(value["piece_open"], ctx.plan["pieces"]) or set(target["after"]) <= done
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
        return Check("C17", "stop", "not_built: prescreen and audit pair", "cap_reached: pieces remain at the leg cap")
    return Check("C17", "pass")


# One ordered table. R2 fills these named slots without changing the loop.
CHECK_ROWS = (
    ("W", row_w), ("W2", row_w2), ("L1", row_l1), ("L2", row_l2), ("F", None),
    ("C1", row_c1), ("C2", None), ("C3", row_c3), ("C3a", row_c3a), ("C4", None),
    ("C5", row_c5), ("C6", row_c6), ("C7", None), ("C8", None), ("C9", None), ("C10", None),
    ("C11", None), ("C12", row_c12), ("C13", row_c13), ("C14", row_c14), ("C15", row_c15),
    ("C16", row_c16), ("C17", row_c17),
)


# @beacon[
#   id=oc-relay@landing_check,
#   slice_labels=opc-relay-series,
#   kind=ast,
#   comment=Runs the fixed landing table in order with accumulated FLAGs and first BACK or STOP precedence.,
# ]
def landing_check(ctx: Landing) -> dict:
    """The relay's entire judgment: §6.4, with later-build checks explicit."""
    checks, flags = [], []
    step_up, waiting = None, None
    for row, evaluate in CHECK_ROWS:
        check = evaluate(ctx) if evaluate else Check(row, "not_built", detail="R2 builds this check")
        checks.append(check.record())
        if check.status in ("flag", "unknown"):
            flags.append(check.record())
        if check.status == "wait" and row == "W":
            waiting = check
            continue  # W2 still observes a running session before another wait.
        if check.status in ("stop", "back", "wait"):
            return {"action": check.status, "reason": check.reason, "detail": check.detail,
                    "checks": checks, "flags": flags, "step_up": step_up}
        if row == "W2" and waiting:
            return {"action": "wait", "reason": "", "detail": waiting.detail,
                    "checks": checks, "flags": flags, "step_up": None}
        if check.status == "step_up":
            step_up = check.data
    if step_up:
        return {"action": "stop", "reason": "not_built: STEP-UP", "detail": step_up["reason"],
                "checks": checks, "flags": flags, "step_up": step_up}
    return {"action": "continue", "reason": "", "detail": "", "checks": checks, "flags": flags, "step_up": None}
