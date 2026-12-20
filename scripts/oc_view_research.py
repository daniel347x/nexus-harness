"""Boom's gatherer, scope gate, and Room-backed stage-seat runner (Destination 2, U9-P1).

Resolves run scope once at entry from exactly three recorded facts (Room.resolve_boom_program,
a recorded session socket, or explicit --programless + --exclusions), re-reads live
Room.program(P).excluded_families before every stage start, routes every seat choice through
oc_seat_posture.choose_seat(..., program=P), isolates each stage attempt in its own attempt
folder, and observes seat completion strictly via Room.session(S) and I-9/I-8 facts.
"""
from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
import hashlib
import inspect
import json
import math
import os
import re
import shlex
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Sequence

import agent_catalog
import oc_seat as seat
import oc_seat_posture as posture
from published_source import stable_entry


def _host_path(value: str | Path) -> Path:
    text = str(value or "")
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", text)
    if m:
        drive, rest = m.group(1).lower(), m.group(2).replace("\\", "/")
        return Path(f"/mnt/{drive}/{rest}")
    return Path(text)


def _pack():
    import oc_pack

    return oc_pack


DEFAULT_RESEARCH_AGENT = "quick-grok47sub-xhigh"
DEFAULT_ANSWER_AGENT = "quick-opus55-xhigh"
DEFAULT_HELPER_AGENT = "quick-ds41go-flash"
STAGE_LADDERS = {
    "gatherer": ("boom_gatherers", "researchAgent", DEFAULT_RESEARCH_AGENT),
    "answerer": ("boom_answerers", "answerAgent", DEFAULT_ANSWER_AGENT),
    "finder": ("helpers", "agent", DEFAULT_HELPER_AGENT),
}
ALREADY_IN_PACKET = "already in the packet"
NO_SUCH_EARLIER = "no such earlier question"
GUARDED_SNIPPET = (
    "Guarded snippet: its head and tail; the elision row names the start_line/end_line that read the "
    "omitted lines."
)
OUTSIDE_OPENING = (
    "Material the gatherer brought from outside the packet, in its order; gaps and qualifications are "
    "not empty sources."
)
RESEARCH_INCOMPLETE = "Research incomplete"
_QUICK_AGENT = re.compile(r"quick-[a-zA-Z0-9-]+")
_WINDOW_KEYS = ("start_line", "end_line", "offset", "limit")
_BODY_KEYS = {"text", "body", "note", "content", "rendered", "renderedtext", "currenttext", "account"}


class ResearchError(RuntimeError):
    """A readable stage failure, carrying known identities/artifacts for the run owner."""

    def __init__(self, message: str, *, code: str | None = None, **details):
        super().__init__(message)
        self.code = code
        self.details = details


class ScopeError(ResearchError):
    """Typed refusal from the three-fact Boom scope gate or live exclusion read."""


@dataclass(frozen=True)
class BoomScope:
    """Immutable run scope decided once at entry from three recorded facts."""

    program: str | None
    programless: bool
    exclusions: tuple[str, ...]
    source: str  # "program" | "session_socket" | "programless"


def _registered_quick(agent: str) -> bool:
    return bool(_QUICK_AGENT.fullmatch(agent or "")) and agent_catalog.get_agent(agent) is not None


def _normalize_exclusions(value: Sequence[str] | str | None) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in value if str(part).strip()]
    return tuple(dict.fromkeys(items))


def _room_error_code(answer: Any) -> str | None:
    if not isinstance(answer, dict):
        return None
    err = answer.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        return str(code) if code else None
    return None


def _require_room_ok(answer: Any, verb: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise ResearchError(f"{verb} unreadable: {err}", code="room_unreadable")
    return answer


# @beacon[
#   id=oc-view-research@read_program_exclusions,
#   slice_labels=opc-boom,opc-program-core,
#   kind=ast,
#   comment=Read live Room.program(P).excluded_families before any stage start; refuses exclusions_not_recorded with the current room program-meta set --exclusions declaration when null, without guessing a family list.,
# ]
def read_program_exclusions(program: str, *, room: Any = None) -> tuple[str, ...]:
    """Read live excluded_families for one program from Room.program(P); fail closed when unrecorded."""
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        ans = active_room.program(program, live=False)
        code = _room_error_code(ans)
        if code == "not_found":
            raise ScopeError(
                f"unknown_target_program: {program} is not recorded in Room.programs",
                code="unknown_target_program",
            )
        _require_room_ok(ans, f"Room.program({program})")
        data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
        raw = data.get("excluded_families")
        if raw is None:
            raise ScopeError(
                f"exclusions_not_recorded: excluded_families is not recorded for {program}; "
                f"declare it with `oc.sh room program-meta set {program} --exclusions <families>`",
                code="exclusions_not_recorded",
            )
        return _normalize_exclusions(raw)
    finally:
        if owned:
            active_room.store.close()


# @beacon[
#   id=oc-view-research@resolve_boom_scope,
#   slice_labels=opc-boom,opc-program-core,
#   kind=ast,
#   comment=Enforce Boom's three-fact scope gate once at entry: Room.resolve_boom_program(target), recorded session socket/id relation in Room, or explicit --programless; anything else refuses unknown_target_program or exclusions_not_recorded.,
# ]
def resolve_boom_scope(
    target: str | None,
    *,
    programless: bool = False,
    exclusions: Sequence[str] | str | None = None,
    room: Any = None,
) -> BoomScope:
    """Resolve Boom scope strictly from three recorded facts; never treat an unknown handle as programless."""
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        clean_target = str(target or "").strip() or None
        if clean_target:
            # Fact 1: Room.resolve_boom_program(target) names a program P.
            resolved = active_room.resolve_boom_program(clean_target)
            r_code = _room_error_code(resolved)
            if r_code is None and isinstance(resolved, dict) and isinstance(resolved.get("data"), dict):
                prog = (
                    resolved["data"].get("program")
                    or resolved["data"].get("id")
                    or resolved["data"].get("program_handle")
                )
                if isinstance(prog, str) and prog.strip():
                    if programless:
                        raise ScopeError(
                            f"scope_conflict: {clean_target} resolves to program {prog}; omit --programless",
                            code="scope_conflict",
                        )
                    prog_exclusions = read_program_exclusions(prog.strip(), room=active_room)
                    return BoomScope(
                        program=prog.strip(),
                        programless=False,
                        exclusions=prog_exclusions,
                        source="program",
                    )
            elif r_code not in (None, "not_found", "unresolved", "invalid_argument"):
                _require_room_ok(resolved, f"Room.resolve_boom_program({clean_target})")

            # Fact 2: target is the socket of a recorded session (or a recorded session id) whose program names P.
            found_program: str | None = None
            open_sock = active_room.open_sessions(socket=clean_target)
            o_code = _room_error_code(open_sock)
            if o_code is None:
                for item in open_sock.get("items") or ():
                    if isinstance(item, dict) and isinstance(item.get("program"), str) and item["program"].strip():
                        found_program = item["program"].strip()
                        break
            elif o_code not in ("not_found", "invalid_argument"):
                _require_room_ok(open_sock, f"Room.open_sessions(socket={clean_target})")

            if found_program is None:
                sess_ans = active_room.session(clean_target, live=False)
                s_code = _room_error_code(sess_ans)
                if s_code is None and isinstance(sess_ans.get("data"), dict):
                    prog = sess_ans["data"].get("program")
                    if isinstance(prog, str) and prog.strip():
                        found_program = prog.strip()
                elif s_code not in (None, "not_found", "invalid_argument"):
                    _require_room_ok(sess_ans, f"Room.session({clean_target})")

            if found_program is not None:
                if programless:
                    raise ScopeError(
                        f"scope_conflict: {clean_target} belongs to program {found_program}; omit --programless",
                        code="scope_conflict",
                    )
                prog_exclusions = read_program_exclusions(found_program, room=active_room)
                return BoomScope(
                    program=found_program,
                    programless=False,
                    exclusions=prog_exclusions,
                    source="session_socket",
                )

        # Fact 3: explicit --programless declaration when target is neither a program nor a recorded session.
        if programless:
            return BoomScope(
                program=None,
                programless=True,
                exclusions=_normalize_exclusions(exclusions),
                source="programless",
            )

        raise ScopeError(
            f"unknown_target_program: {clean_target!r} is neither a recorded program nor a recorded session socket "
            "(declare --programless to run without a program)",
            code="unknown_target_program",
        )
    finally:
        if owned:
            active_room.store.close()


def read_stage_exclusions(run: dict[str, Any], *, room: Any = None) -> tuple[str, ...]:
    """Re-read live exclusions before starting any Boom stage (tightening governs the next stage)."""
    if run.get("programless"):
        return _normalize_exclusions(run.get("exclusions"))
    program = run.get("program")
    if not isinstance(program, str) or not program.strip():
        raise ScopeError(
            "unknown_target_program: run carries neither a recorded program nor programless scope",
            code="unknown_target_program",
        )
    return read_program_exclusions(program.strip(), room=room)


# @beacon[
#   id=oc-view-research@choose_boom_seat,
#   slice_labels=opc-boom,opc-allocator,
#   kind=ast,
#   comment=Choose one Boom stage seat strictly through oc_seat_posture.choose_seat(..., program=P) after live exclusion verification; names the current room program-meta set --exclusions declaration on an unrecorded-policy refusal and never reads env overrides.,
# ]
def choose_boom_seat(
    role: str,
    *,
    program: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    variant: str | None = None,
    refused: Sequence[Any] = (),
    room: Any = None,
    catalog: dict[str, Any] | None = None,
) -> posture.SeatChoice:
    """Route seat selection strictly through oc_seat_posture.choose_seat(..., program=P)."""
    ladder_role, _, _default = STAGE_LADDERS[role]
    if program is not None:
        read_program_exclusions(program, room=room)
    neon_allowed = role != "finder"
    explicit_agent = str(agent or "").strip() or None
    try:
        return posture.choose_seat(
            ladder_role,
            program,
            explicit_agent,
            model,
            variant,
            neon_allowed,
            refused=refused,
            room=room,
            catalog=catalog,
        )
    except posture.SeatChoiceError as error:
        if getattr(error, "code", None) == "not_recorded" and program:
            raise ScopeError(
                f"exclusions_not_recorded: {error}; declare it with `oc.sh room program-meta set {program} --exclusions <families>`",
                code="exclusions_not_recorded",
            ) from error
        raise ResearchError(str(error), code=getattr(error, "code", None)) from error


def research_agent_choice(value=None, *, program: str | None = None, room: Any = None) -> str:
    """Resolve the gatherer seat via oc_seat_posture.choose_seat."""
    choice = choose_boom_seat("gatherer", program=program, agent=value, room=room)
    return choice.agent or DEFAULT_RESEARCH_AGENT


def seat_choices(
    role: str,
    value=None,
    *,
    program: str | None = None,
    room: Any = None,
    catalog: dict[str, Any] | None = None,
) -> list[str]:
    """Plan up to two distinct launchable seats via oc_seat_posture.choose_seat(..., program=P)."""
    chosen: list[str] = []
    refused: list[dict[str, Any]] = []
    explicit = str(value or "").strip() or None
    for idx in range(2):
        req_agent = explicit if idx == 0 else None
        try:
            pick = choose_boom_seat(
                role,
                program=program,
                agent=req_agent,
                refused=refused,
                room=room,
                catalog=catalog,
            )
        except ScopeError:
            raise
        except ResearchError:
            if chosen:
                break
            raise
        if pick.agent and pick.agent not in chosen:
            chosen.append(pick.agent)
        refused.append({"agent": pick.agent, "model": pick.model, "variant": pick.variant})
    if not chosen:
        raise ResearchError(f"No open rung on the boom {role} ladder; nothing started.")
    return chosen


async def prepare_seats(run: dict[str, Any], roles: Sequence[str], *, progress=None, room: Any = None) -> None:
    """Resolve seat choices per stage from live Room exclusions and oc_seat_posture.choose_seat."""
    program = None if run.get("programless") else run.get("program")
    exclusions = read_stage_exclusions(run, room=room)
    plans = run.setdefault("seatChoices", {})
    for role in roles:
        requested = run.get(STAGE_LADDERS[role][1])
        plans[role] = await asyncio.to_thread(seat_choices, role, requested, program=program, room=room)
    await _notify(progress, seatChoices=plans, exclusions=list(exclusions))


def helper_agent_choice(value=None, *, program: str | None = None, room: Any = None) -> str:
    """Resolve the tool-mode gatherer's legwork helper through oc_seat_posture.choose_seat."""
    explicit = str(value or "").strip() or None
    try:
        pick = choose_boom_seat("finder", program=program, agent=explicit, room=room)
        return pick.agent or DEFAULT_HELPER_AGENT
    except ResearchError:
        if explicit and _registered_quick(explicit):
            return explicit
        raise


def research_launch(agent: str) -> dict[str, Any]:
    """Model and variant from agent metadata / native quick descriptor."""
    from engine.state.sessions import native_quick_worker

    native = native_quick_worker(agent)
    if native:
        model = f"{native['engine']}/{native['model']}" if native.get("engine") else str(native["model"])
        variant = native.get("effort")
    else:
        model = seat.agent_model(agent)
        variant = seat.agent_variant(agent)
    return {"agent": agent, "model": f"{model}#{variant}" if variant else model, "variant": variant}


def _model_text(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.split("#", 1)[0]
    if isinstance(value, dict) and value.get("providerID") and value.get("id"):
        return f"{value['providerID']}/{value['id']}"
    return None


def investigator_of(launch: dict, usage=None) -> dict:
    """The seat that actually started, preferring Room/usage model when recorded."""
    gatherer = (usage or {}).get("gatherer") if isinstance(usage, dict) else None
    gatherer = gatherer if isinstance(gatherer, dict) else {}
    return {
        "agent": launch.get("agent"),
        "model": _model_text(gatherer.get("model")) or _model_text(launch.get("model")),
        "effort": gatherer.get("effort") or launch.get("variant"),
        "requested": launch.get("requested") or launch.get("agent"),
        "fallback": bool(launch.get("fallback")),
    }


def investigator_line(info) -> str | None:
    """Render the actual ladder seat and incomplete category if present."""
    if not isinstance(info, dict):
        return None
    incomplete = info.get("researchIncomplete")
    if not (info.get("model") or info.get("agent")):
        return RESEARCH_INCOMPLETE if incomplete else None
    model, effort, agent = info.get("model"), info.get("effort"), info.get("agent")
    pinned = f"{model}:{effort}" if model and effort else (model or agent)
    who = f"{pinned} ({agent})" if agent and pinned != agent else pinned
    line = f"Investigated by {who}"
    if info.get("fallback") and info.get("requested") and info.get("requested") != agent:
        previous = (info.get("seats") or [{}])[0]
        line += f"; {info['requested']} ended {(previous.get('end') or {}).get('phase') or 'without a usable manifest'}, fell back once"
        diagnostic = "; ".join(previous.get("reasons") or [])
        if diagnostic:
            line += ": " + diagnostic
    if incomplete:
        line += "; " + RESEARCH_INCOMPLETE
        end = info.get("end") or {}
        line += f" ({end.get('category') or end.get('phase') or 'unknown'})"
        if info.get("reasons"):
            line += ": " + "; ".join(info["reasons"])
    return line


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=True, indent=2, default=str)


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _write(path: Path, text: str) -> str:
    path.write_text(_lf(text), encoding="utf-8", newline="\n")
    return str(path)


def _identities_only(value):
    if isinstance(value, dict):
        return {key: _identities_only(item) for key, item in value.items()
                if str(key).lower().replace("_", "") not in _BODY_KEYS}
    if isinstance(value, (list, tuple)):
        return [_identities_only(item) for item in value]
    return value


def _packet_hint(packet: dict) -> tuple[bool, object]:
    for key in ("hint", "servedHint", "served_hint"):
        if key in packet:
            return True, packet[key]
    return False, None


def _source_catalog(bundle: dict) -> dict:
    return {key: _identities_only(bundle[key]) for key in
            ("items", "inventory", "coverage", "measurements", "cut", "registry", "purposeFingerprint", "watermark",
             "dependencies", "consolidations", "legs")
            if key in bundle}


def _crop(text, width) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


READ_EVERY_MESSAGE = ("Read every assistant message of each round you look at, not only the round's final one: an agent "
                      "often writes its answer beside a tool call and then ends the round with a one-line final message. "
                      "That holds for the current context file, a native session history and `oc.sh peek` alike; helpers "
                      "may do that reading.")


def _finals_paragraphs(bundle: dict) -> list[str]:
    """The brief's evidence order (FINALs first) and, when there are any, how many consolidators' records the packet
    holds: the table of contents lists every one (packet_toc), so the brief no longer repeats them."""
    finals = bundle.get("consolidations") or []
    out = ["Evidence, in Dan's order. FINALs first: a FINAL is a consolidator's record of a closed scope (a chain, "
           "unit or wave), the result of a consolidator dedicatedly gathering what matters most and carrying it "
           "forward. FINALs are primary evidence, among the most important records in a program and more "
           "important than the Conductor Reports: read them before anything else and select them whole (with no "
           "question, every one; for a question, every one that bears on it, and when in doubt include it; on a "
           "delta, those new or changed since the base). A scope still open has no FINAL yet: its current PREFIX "
           "is the same consolidator's record so far and counts the same way. Leg Results are secondary: "
           "intermediate results that may hold targeted information that never made it into the FINALs or the "
           "Conductor Reports, so pay close attention to them whenever the question may be asking something "
           "found only there: search them, and select the ones that bear on it, whole. Conductor Reports, "
           "decisions and the Ledger keep their place after the FINALs: the journey around and between the "
           "closed scopes, the rulings and the open obligations."
           + ("" if finals else " This program has no FINAL or PREFIX yet.")]
    if finals:
        kinds = [final.get("kind") for final in finals]
        counts = [f"{count} {name}" for count, name in (
            (kinds.count("FINAL"), "FINAL" if kinds.count("FINAL") == 1 else "FINALs"),
            (kinds.count("PREFIX"), "current PREFIX" if kinds.count("PREFIX") == 1 else "current PREFIXes"),
            (kinds.count("history summary"), "current history summary" if kinds.count("history summary") == 1
             else "current history summaries")) if count]
        unread = [str(final.get("handle")) for final in finals if not final.get("read")]
        out.append(f"The consolidators' records: {', '.join(counts)}, each in the deterministic packet whole, in history "
                   "order, under its `### ‹id› · consolidation` heading with its handle; `ap HANDLE` hands one over "
                   "whole. The table of contents lists every one (kind FINAL, current PREFIX or history summary) with "
                   "its scope." + (f" Not readable, so not in the packet: {', '.join(unread)}." if unread else ""))
    return out


def _legs_paragraphs(bundle: dict) -> list[str]:
    """The brief's leg Results, secondary but watched; the table of contents lists every one with its leg, unit and
    note lines (packet_toc), so the brief keeps only the legs that have no block: one count line. None without legs."""
    legs = bundle.get("legs") or []
    if not legs:
        return []
    results = sum(leg.get("status") == "result" for leg in legs)
    others = [leg for leg in legs if leg.get("status") != "result"]
    text = (f"Leg Results (secondary, but watched): {results} of the program's {len(legs)} legs have a Result, and each "
            "of those is in the deterministic packet, whole, in history order, under its `### ‹id› · leg` (a quick "
            "program's: `### ‹id› · quick_leg`) heading with its handle; the table of contents lists every one (kind "
            "`leg Result`) with its leg, unit and note lines. They are available material for your selection: "
            "`render node read {\"node_handle\": \"HANDLE\", \"start_line\": FIRST, \"end_line\": LAST}` with its "
            "note lines hands over one Result alone, `ap HANDLE` its whole socket, prompt included.")
    if others:
        shown = ", ".join(str(leg.get("handle")) for leg in others[:30]) + (" …" if len(others) > 30 else "")
        text += (f" {len(others)} leg{'s have' if len(others) != 1 else ' has'} no Result yet (its socket holds only "
                 f"the prompt) or could not be read, so no Result block: {shown}.")
    return [text]


FRAME_CARD = "the card whole, its Result and Owed a dated snapshot"


def frame_part(orientation: str, *, tools: bool) -> str:
    """The frame as every gatherer's first message carries it, after the brief: the packet's orientation whole
    (oc_view_story.frame_text: the card whole, the SkyView and the current Briefs; in tool mode with the references
    block and the other-sources index appended), exactly as the writer or the answering agent gets it."""
    reader, rest = (("the answering agent", "the SkyView, the current Briefs, then the references block (what the "
                     "program's configuration and its DECISIONs name) and the other-sources index (its sessions)")
                    if tools else ("the writer", "the SkyView and the current Briefs"))
    return (f"# The frame\nThe program's orientation, whole, as {reader} gets it: {FRAME_CARD}; {rest}.\n\n"
            + (orientation or "(This program's packet carries no orientation.)"))


# Tool mode's outside job: a packet at most this long goes inline too, after the frame, the references and the table of
# contents (Dan, 2026-11-16; about 120K Opus tokens, so the gatherer's first message stays near 200K of Grok's 500K).
INLINE_PACKET_CHARACTERS = 264_000
SYMBOL_LINE = ("A `symbol NAME` line is beacon.snippet's guarded call (its header with the file and lines, numbered "
               "lines, the head and tail past 64 lines); on the same line it may pass `start_line=N end_line=M` (a "
               "window), `limit=N`, `max_lines=0` (the whole body), and `file_path=PATH` when the name is ambiguous.")


def references_part(text: str) -> str:
    """The references block as the standing account's gatherer's first message carries it, after the frame (tool mode
    has it inside the orientation, for its answering agent too)."""
    return ("# The references\nBeside the frame, for you alone: the writer never gets them. Reference lines only, never "
            "the records themselves.\n\n" + text.strip("\n"))


def _toc(bundle: dict, scratch: Path, packet_text: str, packet_path: str) -> dict:
    """The table of contents of exactly the packet file just written (oc_view_story.packet_toc), its whole form
    written to packet-toc.md beside it; the inline form goes into the first message."""
    from oc_view_story import packet_toc
    toc_path = str(scratch / "packet-toc.md")
    references = bundle.get("references") if isinstance(bundle.get("references"), dict) else {}
    toc = packet_toc(bundle, text=packet_text, path=packet_path, toc_path=toc_path,
                     listed=references.get("decisions") or ())
    _write(Path(toc_path), toc["text"])
    return {**toc, "path": toc_path}


# @beacon[
#   id=oc-view-research@prepare_research,
#   slice_labels=opc-basic,opc-boom,opc-addressing,
#   kind=ast,
#   comment=Prepare the standing or tool gatherer's existing packet inventory current rounds frame references and table of contents, with the appropriate select-never-answer or gather-never-answer brief resolving scripts/oc.sh via published_source.stable_entry. Keep FINALs first and whole, leg Results watched, asking and company-facing helper rules, earlier questions and measured budgets. Each fallback has a distinct manifest and dossier path; source inputs remain shared.,
# ]
def prepare_research(run: dict, bundle: dict, *, base: dict | None = None, packet: dict | None = None,
                     tools: dict | None = None) -> dict:
    """Write this run's input files and return the gatherer's authoritative prompt.

    `bundle` is the fresh deterministic packet (everything the collector selects,
    whole), with `bundle["changes"]` on a delta; its `consolidations` (every FINAL
    and open scope's current PREFIX) and `legs` (every leg Result, select_sources)
    become the brief's described lists. `base` is the delta's base
    account entry: the standing account's own previous account (a question is
    never a delta). `run["threadFile"]` is a follow-up's earlier-questions block,
    which the writer also receives. There is exactly one output manifest path.
    A fallback's gathererAttempt selects a distinct manifest and dossier path in the same run scratch.
    `packet` (an older stored gathering) is accepted for compatibility and unused:
    the fresh deterministic packet supersedes it.

    Both forms return the first message's "attachment" (written beside the other files), so every gatherer reads
    inline the same frame (frame_part) the writer or the answering agent gets: here the frame alone, after the line
    naming the socket, whose note (this brief) is byte for byte as before.
    `tools` (tool mode: the run's tool_numbers, optionally with "route" and "job", else the run's) returns the
    tool-mode brief instead (_prepare_tool_research), whose attachment is the brief, the frame, the earlier questions
    and the question.
    """
    if tools:
        return _prepare_tool_research(run, bundle, tools)
    from oc_view_cache import CEILING_TOKENS, CHARS_PER_TOKEN, SELECTION_TOKENS, opus_tokens
    from oc_view_story import TOC_CONVENTIONS
    scratch = _host_path(str(run["scratch"]))
    if not scratch.is_absolute():
        raise ResearchError("Research scratch must be an absolute host-readable directory.", scratch=str(scratch))
    scratch.mkdir(parents=True, exist_ok=True)
    suffix = f"-{run['gathererAttempt'] + 1}" if run.get("gathererAttempt") else ""
    manifest_path = str(scratch / f"research-manifest{suffix}.txt")
    delta = run.get("kind") == "delta" and isinstance(base, dict) and isinstance(base.get("account"), dict)
    packet_text = _lf(str(bundle.get("text") or ""))
    packet_path = _write(scratch / "deterministic-packet.txt", packet_text)
    _write(Path(packet_path + ".provenance.json"), _json(_source_catalog(bundle)))
    toc = _toc(bundle, scratch, packet_text, packet_path)
    references = str((bundle.get("references") or {}).get("text") or "") if isinstance(bundle.get("references"), dict) else ""
    inventory = bundle.get("inventory", bundle.get("items", []))
    inventory_path = _write(scratch / "fresh-identities.json", _json(_identities_only(inventory)))
    current = bundle.get("currentText") or bundle.get("current") or ""
    current_path = _write(scratch / "current-context.txt", current if isinstance(current, str) else _json(current))
    base_path = changes_path = None
    base_text = ""
    if delta:
        base_text = str(base["account"].get("text") or "")
        base_path = _write(scratch / "base-account.md", base_text)
        changes = bundle.get("changes") or {}
        changes_path = _write(scratch / "changes-since-base.txt", str(changes.get("text") or ""))
        _write(Path(changes_path + ".provenance.json"), _json(_source_catalog(changes)))
    earlier_path = run.get("threadFile")
    earlier = _host_path(str(earlier_path)).read_text(encoding="utf-8") if earlier_path else ""
    frame = opus_tokens(str(bundle.get("orientation") or "")) + opus_tokens(base_text) + opus_tokens(earlier) + \
        opus_tokens(current if isinstance(current, str) else _json(current))
    # The selection target, less only what the writer's frame leaves under the ceiling (never below 60K): at the edge
    # the gatherer aims at the room left, and the owner's trim order (_within_ceiling) handles any overshoot.
    aim = max(60_000, min(SELECTION_TOKENS, CEILING_TOKENS - frame))
    aim_chars, ceiling_chars = int(aim * CHARS_PER_TOKEN), int((CEILING_TOKENS - frame) * CHARS_PER_TOKEN)
    question = run.get("hint") is not None

    title = str(run.get("title") or run.get("target") or run.get("program") or "program")
    target = str(run.get("target") or run.get("program"))
    launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
    prompt = [
        "You are a QUICK WORKER selecting evidence for the boom. A separate sealed writer writes the account; "
        "you select, you never answer.",
        f"Target: {title} ({target}). Run: {run['runId']}. Build: {'a delta on a base account' if delta else 'a full account'}.",
        "Purpose: give the writer the evidence it needs to recover the program's purpose, journey and substantial "
        "remaining work before its current tip" + (", and to answer Dan's question below." if question else "."),
        f"Output manifest: {manifest_path}",
        f"The deterministic packet: every program record the collector selects, whole, in source order: {packet_path} "
        "(its sources, windows and cut are in the .provenance.json beside it).",
        f"Fresh identities-only inventory of every candidate record: {inventory_path}",
        f"Newest current Conductor/primary-worker context, in whole rounds, each message marked written along the way "
        f"or its round's final reply (the writer receives it anyway): {current_path}",
        "Your first message carries the frame inline, as the writer gets it, then "
        + ("the references block (every Anchor Point, Dock, slice group, parcel and file path the program's "
           "StageConfiguration, or a quick program's `policy:` block, names, and each DECISION that brings in a reference "
           "the packet neither carries nor names: reference lines only, which the writer never sees, so hand over with "
           "`ap`, `dock` or `estate` lines what the account needs), then " if references else "")
        + "the packet's table of contents.",
    ]
    if delta:
        prompt += [
            f"The base account, which the writer receives whole: {base_path}",
            f"The changes since the base: {changes_path}. It holds every record new or revised since the base was "
            "written (plans, scopes, the Ledger and state only when they changed), plus changes an earlier delta did "
            "not select. Select what the base does not already reflect. When all of it matters and fits, approve it "
            f"whole with the one manifest line `file {changes_path}`.",
        ]
    elif question:
        prompt.append("Dan's question leads this selection. Select from the packet, and from anything else worth reading, "
                      "the records that answer it, wherever they sit in the program's history (early records as readily "
                      "as recent ones), whole where they matter, plus enough of the program's journey for perspective.")
    else:
        prompt.append("Select from the packet, and from anything else worth reading, the evidence for a good account: "
                      "the FINALs first, then whole Conductor Reports, decisions and the Ledger for the journey around "
                      "them, and any leg Result that holds something material they leave out.")
    if earlier:
        prompt.append(f"Earlier questions about this program come with this one, because their answers hold something it "
                      f"needs: {earlier_path} holds them with their answers, verbatim, oldest first (the writer receives "
                      "it too). Read it first. Select for the new question read in that light; it often needs more depth "
                      "on what an earlier answer only touched.")
    prompt += _finals_paragraphs(bundle)
    prompt.append(READ_EVERY_MESSAGE)
    prompt += _legs_paragraphs(bundle)
    prompt.append(TOC_CONVENTIONS)
    prompt += [
        f"Budget: your selection should render to about {aim_chars:,} characters (about {aim:,} Opus tokens at "
        f"{CHARS_PER_TOKEN} characters per token); the writer adds orientation, current messages"
        + (", the base account" if delta else "") + (", the earlier questions" if earlier else "")
        + " and the question. Never more than about "
        f"{max(aim_chars, ceiling_chars):,} characters: the owner trims anything over the writer's ceiling, oldest first.",
        "Read-only sources are unrestricted: APs anywhere, archived handles and line windows, reports/sockets, saved "
        "searches/sifts/estates, Project Maps/documentation, repository files/code, native session histories and useful "
        "references. Follow maps and slices for mapped code; distinguish primary snippets from named worktree bytes "
        "and record observed revisions/hashes when consequential. Outside evidence is allowed when it improves context.",
        f"You may ask questions ONLY of this target's current Conductor through `bash {launcher} ask "
        f"{shlex.quote(target)} --max 540` and the recorded Q&A path. On exit 2, use its --wait-on line rather than "
        "resending. Include the answer/source in context, labelled as a Conductor answer rather than independently "
        "checked evidence. No steers, rulings, direction, acceptance or changes to the target's work.",
        "Write only your own scratch artifacts, own socket receipt, permitted helper artifacts and recorded Q&A. "
        + (
            "Respect this program's recorded excluded model families ("
            + ", ".join(run.get("exclusions") or ())
            + ") when starting any helper. "
            if run.get("exclusions")
            else "Useful legwork helpers may follow the harness's current CAST rules. "
        )
        + "Never write target/source/code records, move archives, refresh map/cache, restart a service or open a "
        "visible browser.",
        "The hand-off is the one UTF-8 manifest file above, using existing oc_pack grammar in chronological source order: "
        "ap HANDLE for a whole note; file ABSOLUTE_PATH for saved actual material; render FAMILY VERB JSON for a read "
        "or exact line window; map/skyview/dock/estate/symbol/text/note also retain their existing meanings. One-based "
        "start_line/end_line are inclusive; offset/limit are zero-based skip/count. Whole APs must not be silent guard "
        "excerpts. " + SYMBOL_LINE,
        "For archived descendants of a live subtree, use an archive-inclusive generic render, not the archive-unaware "
        "ap subtree shortcut. Preserve archive labels, source line numbers, clocks, selected/omitted reasons and gaps.",
        "Save search/sift/estate/render reports out of band, then include their actual text with file. A render with "
        "output_file returns an acknowledgement, NOT a source body. node.search has no output_file. Preserve query, "
        "scope, exact parameters and page completeness, paging when completeness matters. A <saved file>.provenance.json "
        "sidecar can carry these facts, source windows/clocks/archive origin and coverage/dependencies for the renderer.",
        "Select, never answer: short source-linked road signs are useful; do not draft the account or copy source prose "
        "into a new summary instead of selecting it. You do not publish an account or write any answer AP. After saving "
        "the manifest, put a brief selection receipt under ## Result in your own socket.",
        "Earlier boom accounts and answer APs, fork Results, and Navigator or other human-readable accounts are "
        "commentary: select the records they cite, not them, unless the question is about the account itself. A FINAL "
        "or PREFIX is not commentary: it is the program's own record.",
        "Optimize elapsed time without weakening evidence.",
        "Effective question (JSON, null means none: the program's standing account): " + json.dumps(run.get("hint"), ensure_ascii=True),
    ]
    brief = "\n\n".join(prompt) + "\n"
    # The frame inline, after the line naming its socket (whose note, this brief, it reads); then, for the gatherer
    # alone, the references block and the table of contents. The writer's input never holds either.
    parts = [frame_part(str(bundle.get("orientation") or ""), tools=False)]
    if references:
        parts.append(references_part(references))
    parts.append(toc["inline"].strip("\n"))
    attachment = "\n\n".join(parts) + "\n"
    attachment_path = _write(scratch / "gatherer-first-message.md", attachment)
    return {"prompt": brief, "attachment": attachment, "attachmentPath": attachment_path, "manifestPath": manifest_path,
            "tocPath": toc["path"], "toc": toc["measure"],
            "baselinePath": packet_path, "packetPath": packet_path, "inventoryPath": inventory_path,
            "currentPath": current_path, "basePath": base_path, "changesPath": changes_path,
            "delta": delta, "aimCharacters": aim_chars, "logPath": str(scratch / "gatherer.log")}


def _prepare_tool_research(run: dict, bundle: dict, tools: dict) -> dict:
    """prepare_research's tool form (specification [ap:GMOCN3] §6, Appendix B, [ap:UZA2ED] tweak 3; contract
    [ap:547BDB] §0, §2): the same input files, the brief (the socket's note), and the first message's attachment
    (the brief, the frame, the earlier questions, the question last). A tool answer is a question: never a delta.
    Who is waiting on the answer (oc_view_answer.waiting_paragraph: the asking prompt author or program session, never
    to be asked or paused) goes just before the asking paragraph and into the chained-ask request.
    A fallback's output paths are distinct; the packet and all source inputs stay shared."""
    from oc_view_answer import DAN_ON_ASKING, chained_ask_request, waiting_paragraph, waiting_seats
    from oc_view_cache import CHARS_PER_TOKEN, opus_tokens
    from oc_view_story import TOC_CONVENTIONS
    from oc_view_answer import run_asker
    from oc_view_summary import THREAD_HEAD, question_head
    scratch = _host_path(str(run["scratch"]))
    if not scratch.is_absolute():
        raise ResearchError("Research scratch must be an absolute host-readable directory.", scratch=str(scratch))
    scratch.mkdir(parents=True, exist_ok=True)
    suffix = f"-{run['gathererAttempt'] + 1}" if run.get("gathererAttempt") else ""
    manifest_path, dossier_path = str(scratch / f"research-manifest{suffix}.txt"), str(scratch / f"dossier{suffix}.md")
    packet_text = _lf(str(bundle.get("text") or ""))
    packet_path = _write(scratch / "deterministic-packet.txt", packet_text)
    _write(Path(packet_path + ".provenance.json"), _json(_source_catalog(bundle)))
    toc = _toc(bundle, scratch, packet_text, packet_path)
    inventory_path = _write(scratch / "fresh-identities.json",
                            _json(_identities_only(bundle.get("inventory", bundle.get("items", [])))))
    current = bundle.get("currentText") or bundle.get("current") or ""
    current = current if isinstance(current, str) else _json(current)
    current_path = _write(scratch / "current-context.txt", current)
    route = tools.get("route") or run.get("route") or "direct"
    job = tools.get("job") or run.get("job") or ("select" if route == "gathered" else "outside")
    # Dan (2026-11-16): on the outside job a small packet goes inline too, the same bytes as the file; never on select.
    inline_packet = job == "outside" and len(packet_text) <= INLINE_PACKET_CHARACTERS
    ceiling, selection = int(tools["ceiling"]), int(tools["selection"])
    thread = run.get("thread") if isinstance(run.get("thread"), dict) else {}
    picks = _host_path(str(run["threadFile"])).read_text(encoding="utf-8") if run.get("threadFile") else ""
    picks = picks[len(THREAD_HEAD):].lstrip("\n") if picks.startswith(THREAD_HEAD) else picks
    block = str(thread.get("block") or "")
    orientation = str(bundle.get("orientation") or "")
    question = json.dumps(run.get("hint"), ensure_ascii=True)
    frame = opus_tokens(orientation) + opus_tokens(picks) + opus_tokens(current) + opus_tokens(question)
    if route == "gathered":
        packet_tokens = None
        room = max(0, ceiling - frame)
        aim = max(selection // 2, min(selection, room))  # the selection aim S, never below S/2 at the edge
    else:
        packet_tokens = (run.get("plan") or {}).get("estimatedTokens")
        if not isinstance(packet_tokens, int):
            packet_tokens = opus_tokens(str(bundle.get("text") or "")) + opus_tokens(picks) + opus_tokens(question)
        room = aim = max(0, ceiling - packet_tokens)       # H = C - P: the outside hand-off's room
    exclusions = _normalize_exclusions(run.get("exclusions"))
    title = str(run.get("title") or run.get("target") or run.get("program") or "program")
    target = str(run.get("target") or run.get("program"))
    asked = f'"{target}"' if re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", target) else shlex.quote(target)
    launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
    ask_flags = "--wait --max 540"
    sources = scratch / "other-sources.json"
    earlier_files = [row["path"] for row in thread.get("offered") or [] if row.get("path")]

    files = [f"- the deterministic packet: every program record the collector selects, whole, in source order: "
             f"{packet_path} (its sources, windows and cut are in the .provenance.json beside it);",
             f"- the identities-only inventory of every candidate record: {inventory_path};",
             "- the newest current Conductor/primary-worker context, in whole rounds, each message marked written along "
             f"the way or its round's final reply (the answering agent receives it anyway): {current_path};"]
    if sources.is_file():
        files.append(f"- the other-sources index as data (each entry with its fields, notes and qualifiers): {sources};")
    if earlier_files:
        files.append(f"- every offered earlier question with its whole answer: {earlier_files[0]}"
                     + (f" … {earlier_files[-1]}" if len(earlier_files) > 1 else "") + ";")
    files.append(f"- the manifest you write: {manifest_path}; your dossier: {dossier_path}.")
    prompt = [
        "You are a QUICK WORKER gathering for the boom's tool mode. An answering agent with tools answers Dan's question "
        "from what you hand over; you gather, you never answer.",
        f"Target: {title} ({target}). Run: {run['runId']}. Route: {route}; your job: {job}.",
        f"Output manifest: {manifest_path}",
        f"Your first message holds, below this brief, the frame ({FRAME_CARD}; the SkyView and the current Briefs), "
        "then the references block (every Anchor Point, Dock, slice group, parcel and file path the program's "
        "StageConfiguration, or a quick program's `policy:` block, names, and each DECISION that brings in a reference "
        "the packet neither carries nor names: reference lines only) and the other-sources index (the program's "
        "sessions), as the answering agent gets them; then the packet's table of contents, "
        + ("the whole packet, " if inline_packet else "") + ("the earlier questions, " if picks or block else "")
        + "and Dan's question, last; you need not read your socket, which holds this brief. The rest is at these "
        "paths:\n" + "\n".join(files)]
    if job == "outside":
        prompt.append(f"Your job: the program's whole deterministic packet goes to the answering agent as it is (about "
                      f"{packet_tokens:,} tokens with the frame): do not select from it. Your job is what lies outside "
                      "it: the items the references block and the other-sources index name, the code (through the Project Map, the Slice Catalog "
                      "and `beacon.snippet`), session histories, and the program's agents, by asking. Hand over what "
                      "bears on the question. A record of the packet needs no manifest line (the owner leaves it out, "
                      "already in the packet): name it by handle in your dossier when it matters."
                      + (" The whole packet is also inline in your first message, under `# The packet` after the table "
                         "of contents: the same bytes as the file, so the table's ids and lines index both; read it "
                         "there, with no tool reads." if inline_packet else ""))
    else:
        prompt.append("Your job: the packet is over the direct budget, so the answering agent reads your selection from "
                      "it, not the whole packet. Dan's question leads this selection. Select from the packet the records "
                      "that answer it, wherever they sit in the program's history (early records as readily as recent "
                      "ones), whole where they matter, plus enough of the program's journey for perspective; and do the "
                      "same outside work: the items the references block and the other-sources index name, the code (through the Project Map, "
                      "the Slice Catalog and `beacon.snippet`), session histories, and the program's agents, by asking.")
        prompt += _finals_paragraphs(bundle)
    prompt.append(READ_EVERY_MESSAGE + f" Session histories: `bash {launcher} peek --sid ‹id› --index`, then `--at N`; "
                  f"`bash {launcher} search --grep …`.")
    if job != "outside":
        prompt += _legs_paragraphs(bundle)
    prompt.append(TOC_CONVENTIONS)
    waiting = waiting_paragraph(run)
    if waiting:
        prompt.append(waiting)
    prompt += [
        f"**Ask.** Dan, on asking the program's agents: {DAN_ON_ASKING} Ask whenever one of the program's agents is "
        "likely to know: the Conductor first, since it holds the program's whole thread; the agent that did the work "
        "directly (a leg's worker, a RECON, an auditor: the sessions index shows them) when it clearly holds the better "
        "answer. Ask more than once when that helps: one specific question per ask, with handles. An idle agent "
        "directly, with the command below, in the foreground; on exit 2 run its printed `--wait-on` line again, in the "
        "foreground, never resending; exit 4 means it is busy (its refusal prints the retry) or near its context "
        "limit: ask its Conductor to relay, or read its history; never pass `--force-context`. A running agent: "
        "through its Conductor, with the request at the end of this brief. A trimmed agent can only be read. Label "
        "every answer as that agent's word, not checked evidence, and check what can be checked. Every Q&A you use "
        "goes into your dossier verbatim, so the answering agent never asks it again. Each ask records its 💬 Q&A "
        "under your own socket, outside the program; waking an agent costs it a cold prompt cache once, and the "
        "program looks busy while it answers: both are accepted.\n\n"
        f"How to ask, the question in a quoted heredoc:\n```\nbash {launcher} ask ‹id or {asked}› {ask_flags} "
        "<<'EOF'\n‹the question›\nEOF\n```",
        "**Summaries.** You may hand over your own summaries of what you read, labelled as yours, with the handles they "
        "cover; never in place of a record the question turns on: hand that over whole.",
        "**Gather, never answer.** You never draft the answer: hand over records whole, your labelled summaries and "
        "the Q&As. You publish no account and write no answer AP. After saving the manifest, put a short receipt under "
        "## Result in your own socket.",
        "**Save usable evidence early.** Write a valid manifest once you have useful material, before you run out of "
        "context. Update it as you go. In your dossier, name important sources or checks you could not finish.",
        f"**The hand-off.** One manifest at {manifest_path}, in the oc_pack grammar below, in the order the answering "
        f"agent should read it; your dossier at {dossier_path}, listed with one `file {dossier_path}` line. The dossier "
        "holds your summaries, each under `### Summary by the gatherer · ‹what it covers›` with a next line `Covers: "
        "‹handles›`, then every Q&A you used, each under `### Q&A · ‹agent id› (‹its row›) · ‹asked at›`: the "
        "question, then `oc.sh ask`'s output verbatim. "
        + ("An earlier question you attach takes one line `earlier N`, N its number in the list below this brief." if block
           else "`earlier N` attaches an earlier question about this program; this question has none to offer."),
        f"**The budget, measured.** The answering agent's first message may not exceed about {ceiling:,} tokens (C); "
        + (f"without your hand-off it is about {packet_tokens:,}, so your hand-off has about {room:,} tokens (about "
           f"{int(room * CHARS_PER_TOKEN):,} characters at {CHARS_PER_TOKEN} characters a token). "
           if job == "outside" else
           f"its frame (orientation, the current context, the earlier questions and the question) is about {frame:,}, so "
           f"your selection and your outside material together have about {room:,} tokens; your selection should render "
           f"to about {int(aim * CHARS_PER_TOKEN):,} characters (about {aim:,} tokens at {CHARS_PER_TOKEN} characters a "
           "token). ")
        + f"After writing the manifest, run `bash {launcher} view_run --measure {run['runId']}`: it renders your "
        "manifest exactly as the owner will and prints the hand-off's size, the whole first message against C, the "
        "room left and any gaps (exit 0: it fits; 1: over, its last line says by how much; 2: the run or the manifest "
        "cannot be read). Trim or summarize until it fits, then measure again. Aim at what the question needs, not at "
        "the room.",
        "Read-only sources are unrestricted: APs anywhere, archived handles and line windows, reports/sockets, saved "
        "searches/sifts/estates, Project Maps/documentation, repository files/code, native session histories and useful "
        "references. Follow maps and slices for mapped code; distinguish primary snippets from named worktree bytes "
        "and record observed revisions/hashes when consequential. Outside evidence is allowed when it improves context. "
        + ("No web lookups when this program declares restricted exclusions." if exclusions else
           "Web lookups: only public references, never with program content in the query."),
        "No steers, rulings, direction, acceptance or changes to the target's work: a chained ask is a question to the "
        "Conductor, which decides.",
        "Write only your own scratch artifacts, own socket receipt, permitted helper artifacts and recorded Q&A. "
        + (
            "Respect this program's recorded excluded model families ("
            + ", ".join(exclusions)
            + ") when starting any helper. "
            if exclusions
            else f"Legwork helpers are welcome for wide reading (override: {run.get('helperAgent') or DEFAULT_HELPER_AGENT}). "
        )
        + "Never write target/source/code records, move archives, refresh map/cache, restart a service or open a "
        "visible browser.",
        "The manifest's grammar is oc_pack's: ap HANDLE for a whole note; file ABSOLUTE_PATH for saved actual material; "
        "render FAMILY VERB JSON for a read or exact line window; map/skyview/dock/estate/symbol/text/note also retain "
        "their existing meanings; `earlier N` is the boom's own line for an earlier question. One-based "
        "start_line/end_line are inclusive; offset/limit are zero-based skip/count. Whole APs must not be silent guard "
        "excerpts. Records of the packet and outside material are told apart by node identity, never by title. "
        + SYMBOL_LINE,
        "For archived descendants of a live subtree, use an archive-inclusive generic render, not the archive-unaware "
        "ap subtree shortcut. Preserve archive labels, source line numbers, clocks, selected/omitted reasons and gaps.",
        "Save search/sift/estate/render reports out of band, then include their actual text with file. A render with "
        "output_file returns an acknowledgement, NOT a source body. node.search has no output_file. Preserve query, "
        "scope, exact parameters and page completeness, paging when completeness matters. A <saved file>.provenance.json "
        "sidecar can carry these facts, source windows/clocks/archive origin and coverage/dependencies for the renderer.",
        "Earlier boom accounts and answer APs, fork Results, and Navigator or other human-readable accounts are "
        "commentary: hand over the records they cite, not them, unless the question is about the account itself. A "
        "FINAL or PREFIX is not commentary: it is the program's own record.",
        f"**A running agent, through its Conductor.** Ask the Conductor (`bash {launcher} ask {asked} {ask_flags}`, the "
        "request in the heredoc) with this request, the ‹…› filled in:\n\n"
        + chained_ask_request("gatherer", launcher=launcher, target=target,
                              waiting=[seat["session"] for seat in waiting_seats(run)]),
    ]
    brief = "\n\n".join(prompt) + "\n"
    parts = [brief.rstrip("\n"), frame_part(orientation, tools=True), toc["inline"].strip("\n")]
    if inline_packet:
        parts.append("# The packet\nThe deterministic packet, whole: the same bytes as " + packet_path + ".\n\n"
                     + packet_text.strip("\n"))
    if picks or block:
        earlier = ["# The earlier questions\nEarlier questions about this program, by Dan or by agents."
                   + (" Those attached already hold something the new question needs: read them first, and gather for "
                      "the new question read in that light; it often needs more depth on what an earlier answer only "
                      "touched." if picks else "")
                   + ((" The others below" if picks else " Those below") + " are yours to attach, by the bar, with one "
                      "line `earlier N`, when what you read shows the new question needs one." if block else "")]
        if picks:
            earlier.append("## Attached already\nThe question selector attached these, oldest first, each with its "
                           "stored answer verbatim; the answering agent gets them whole (no `earlier` line needed). The "
                           "answers are earlier model-written accounts, not evidence.\n\n" + picks.strip("\n"))
        if block:
            earlier.append(block)
        parts.append("\n\n".join(earlier))
    parts.append(question_head("#", run_asker(run)) + "\n" + question)
    attachment = "\n\n".join(parts) + "\n"
    attachment_path = _write(scratch / "gatherer-first-message.md", attachment)
    return {"prompt": brief, "attachment": attachment, "attachmentPath": attachment_path, "manifestPath": manifest_path,
            "tocPath": toc["path"], "toc": toc["measure"], "packetInline": inline_packet,
            "dossierPath": dossier_path, "baselinePath": packet_path, "packetPath": packet_path,
            "inventoryPath": inventory_path, "currentPath": current_path, "basePath": None, "changesPath": None,
            "delta": False, "route": route, "job": job, "ceilingTokens": ceiling, "packetTokens": packet_tokens,
            "frameTokens": frame, "roomTokens": room, "aimTokens": aim, "aimCharacters": int(aim * CHARS_PER_TOKEN),
            "logPath": str(scratch / "gatherer.log")}


async def _notify(progress, **updates):
    if progress is not None:
        value = progress(**updates)
        if inspect.isawaitable(value):
            await value


def _quiet_call(log_path, function, *args, **kwargs):
    with Path(log_path).open("a", encoding="utf-8", newline="\n") as stream:
        with redirect_stdout(stream), redirect_stderr(stream):
            return function(*args, **kwargs)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _session_usage(sid: str, session=None, *, room: Any = None) -> dict:
    from engine.room import Room
    from oc_view_reports import report_messages
    from oc_client import msg_tokens, msg_type

    result = {
        "sessionId": sid, "source": "Room-routed own assistant turns", "status": "unavailable",
        "input": None, "output": None, "reasoning": None, "cache_read": None, "cache_write": None,
        "cost": None, "turns": None, "account": None, "model": None, "effort": None,
    }
    owned = False
    active_room = room
    try:
        if session is None:
            if active_room is None:
                active_room = Room.open()
                owned = True
            ans = active_room.session(sid, live=False)
            _require_room_ok(ans, f"Room.session({sid})")
            session = ans.get("data") or {}
        messages = report_messages(sid, room=active_room, session=session)
        own = [m for m in messages if msg_type(m) == "assistant"]
        result.update(
            model=session.get("model"),
            effort=session.get("variant") or session.get("effort"),
            account=session.get("login"),
            turns=len(own),
            messageIds=[m.get("id") for m in own],
        )
        if not own:
            result["error"] = "No own assistant turns with usage are available; no zero spend is claimed."
            return result
        totals = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0}
        for message in own:
            tok = msg_tokens(message)
            totals["input"] += tok["input"]
            totals["output"] += tok["output"]
            totals["reasoning"] += tok["reasoning"]
            totals["cache_read"] += tok["cache"]["read"]
            totals["cache_write"] += tok["cache"]["write"]
        result.update(totals)
        result["status"] = "available"
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        if owned and active_room is not None:
            active_room.store.close()
    return result


def _collect_native_usage(sid: str, *, room: Any = None) -> dict:
    from engine.room import Room

    usage: dict[str, Any] = {
        "gatherer": _session_usage(sid, room=room),
        "helpers": [],
        "helpersCoverage": "Observed Room parent descendants.",
    }
    owned = room is None
    active_room = Room.open() if owned else room
    try:
        ans = _require_room_ok(active_room.open_sessions(), "Room.open_sessions")
        sessions = [s for s in (ans.get("items") or ()) if isinstance(s, dict) and s.get("id")]
        parents, seen = {sid}, {sid}
        while parents:
            children = [s for s in sessions if s["id"] not in seen and s.get("parent") in parents]
            parents = {s["id"] for s in children}
            seen.update(parents)
            usage["helpers"].extend(_session_usage(s["id"], s, room=active_room) for s in children)
    except Exception as error:
        usage["helpersError"] = f"{type(error).__name__}: {error}"
    finally:
        if owned:
            active_room.store.close()
    return usage


def _pagination(text: str, metadata=None) -> dict:
    """Typed-first pagination reader: reads structured ``metadata['pagination']`` or JSON reply fields first.

    Flagged external-runtime fallback: NEXUS ``node.search`` / ``slice_group.sift`` return plain-text grep reports
    carrying ``has_more: true|false`` / ``PAGINATION ACTIVE`` without a JSON envelope; when no structured pagination
    object is present, this single reader parses those report markers.
    """
    obj = metadata if isinstance(metadata, dict) else None
    if obj is None and isinstance(text, str) and text.lstrip().startswith("{"):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            obj = parsed
    obj = obj or {}
    page = obj.get("pagination") if isinstance(obj.get("pagination"), dict) else obj
    if "has_more" in page or "hasMore" in page or page.get("status") == "unknown":
        return {key: page[key] for key in ("has_more", "hasMore", "next_offset", "nextOffset", "offset", "pages",
                                           "status", "reason") if key in page}
    # Flagged text-only fallback for plain-text NEXUS search/sift replies without structured pagination metadata.
    flags = re.findall(r'["\']?has_more["\']?\s*[:=]\s*(true|false)', text or "", re.I)
    if flags:
        return {"has_more": flags[-1].lower() == "true"}
    if "PAGINATION ACTIVE" in (text or ""):
        return {"status": "unknown", "reason": "Saved report indicates pagination; completion was not recorded."}
    return {}


def _reply_facts(text: str) -> dict:
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        obj = {}
    obj = obj if isinstance(obj, dict) else {}
    facts = {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "bytes": len(text.encode("utf-8")),
             "archived": "ARCHIVED NODE" in text or "(archived)" in text,
             "pagination": _pagination(text, obj)}
    for key in ("createdAt", "modifiedAt", "created_at", "modified_at", "archive_origin", "archiveOrigin"):
        if key in obj:
            facts[key] = obj[key]
    if "ARCHIVED NODE" in text:
        facts["archiveOrigin"] = next(line for line in text.splitlines() if "ARCHIVED NODE" in line)
    facts["acknowledgementOnly"] = bool(obj.get("path_record") or obj.get("outputPath") or
                                       (obj.get("output_file") and (obj.get("success") is True or obj.get("written"))))
    facts["guarded"] = bool(obj.get("guarded") or obj.get("truncated") or obj.get("read_guard") or
                            re.search(r"(?im)^\s*(?:\.\.\.|…)\s*\|.*\b(?:not shown|elided|omitted)\b", text))
    facts["guardOnly"] = bool(facts["guarded"] and obj and not any(obj.get(key) for key in ("text", "body", "content", "lines")))
    return facts


class _ResearchReads:
    """Record the existing renderer's reads without changing seat-base rendering."""

    def __init__(self, wf):
        self.wf, self.calls = wf, []

    async def read_note_text(self, handle):
        return await self.call("node", "read", {"node_handle": handle, "max_lines": 0})

    async def call(self, family, verb, params=None):
        params = dict(params or {})
        if (family, verb) in (("node", "read"), ("anchor", "point.read")) and not any(key in params for key in _WINDOW_KEYS):
            if not params.get("output_file"):
                params["max_lines"] = 0
        call = {"family": family, "verb": verb, "params": copy.deepcopy(params)}
        self.calls.append(call)
        if self.wf is None:
            raise RuntimeError("Workflowy source connection is unavailable.")
        text = await self.wf.call(family, verb, params)
        call.update(_reply_facts(text))
        if params.get("output_file") or params.get("size_only") or call["acknowledgementOnly"]:
            raise ValueError("Acknowledgement/size-only response is not a source body; include saved material with an explicit file item.")
        if call["guardOnly"]:
            raise ValueError("Read-guard stub is not a source body; the omitted source remains unread.")
        return text


def _file_facts(path: str, rendered: str) -> dict:
    file = _host_path(path)
    raw = file.read_bytes()
    facts = {
        "kind": "file",
        "path": str(file),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "renderedSha256": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
        "hashMatchesRendered": _lf(raw.decode("utf-8", errors="replace")) == rendered,
    }
    sidecar = Path(str(file) + ".provenance.json")
    if sidecar.exists():
        try:
            facts["provenance"] = json.loads(sidecar.read_text(encoding="utf-8"))
            facts["pagination"] = _pagination("", facts["provenance"])
        except (ValueError, OSError) as error:
            facts["provenanceError"] = str(error)
    return facts


def lift_earlier(manifest: str) -> tuple[str, list[str]]:
    """Split the boom-local `earlier N` lines out of a manifest before oc_pack reads it (contract [ap:547BDB] §2):
    (the rest, line for line, and each `earlier` line's argument in the order written). A `note` written just before
    an `earlier` line belongs to it and goes with it; lines inside a `note … end` block are never lifted. A manifest
    without `earlier` lines comes back exactly as it was."""
    kept, lifted, pending, in_note = [], [], [], False
    for raw in manifest.splitlines():
        line = raw.strip()
        kind, _, rest = line.partition(" ")
        if in_note:
            pending.append(raw)
            in_note = line.lower() != "end"
        elif not line or line.startswith("#"):
            (pending if pending else kept).append(raw)
        elif kind.lower() == "note":
            pending.append(raw)
            in_note = not rest.strip()
        elif kind.lower() == "earlier":
            lifted.append(rest.strip())
            pending = []
        else:
            kept.extend(pending)
            kept.append(raw)
            pending = []
    if not lifted:
        return manifest, []
    return "\n".join(kept + pending) + "\n", lifted


_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def packet_records(packet) -> dict:
    """The packet's records by full UUID, render_manifest's `packet_handles`: {uuid: {"handle", "ranges",
    "lineCount", "full"}} from the deterministic packet's items (every record whose text it carries, with the
    note lines it carries)."""
    records = {}
    for item in (packet or {}).get("items") or []:
        uuid = str(item.get("id") or "").lower()
        if not _UUID.fullmatch(uuid):
            continue
        record = records.setdefault(uuid, {"handle": item.get("handle"), "ranges": [], "lineCount": item.get("lineCount"),
                                           "full": False})
        record["ranges"] += [list(window) for window in item.get("ranges") or []]
        record["full"] = record["full"] or bool(item.get("full"))
    return records


def _note_read(kind, locator):
    """(node handle, first line, last line or None) for a manifest item that reads one note, whole or a window;
    None for anything else (a subtree, a search, a render, a symbol, a file, text)."""
    if kind == "ap":
        parts = locator.split()
        return (parts[0], 1, None) if len(parts) == 1 else None
    match = re.match(r"^(\S+)\s+(\S+)\s+(\{.*\})\s*$", locator) if kind == "render" else None
    if not match or (match.group(1), match.group(2)) not in (("node", "read"), ("anchor", "point.read")):
        return None
    try:
        params = json.loads(match.group(3))
    except ValueError:
        return None
    handle = params.get("node_handle") if isinstance(params, dict) else None
    if not isinstance(handle, str) or not handle.strip() or params.get("size_only") or params.get("output_file"):
        return None
    try:
        if "start_line" in params or "end_line" in params:
            first = int(params.get("start_line") or 1)
            return handle.strip(), first, int(params["end_line"]) if params.get("end_line") else None
        if "offset" in params or "limit" in params:
            first = int(params.get("offset") or 0) + 1
            return handle.strip(), first, first - 1 + int(params["limit"]) if params.get("limit") else None
    except (TypeError, ValueError):
        return None
    return handle.strip(), 1, None


def _covered(record, first, last) -> bool:
    """Whether the packet carries note lines first..last (last None: to the note's end) of this record."""
    if record.get("full"):
        return True
    last = record.get("lineCount") if last is None else last
    if not isinstance(last, int):
        return False
    merged = []
    for start, end in sorted((int(a), int(b)) for a, b in record.get("ranges") or []):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return any(start <= first and last <= end for start, end in merged)


async def _identity(wf, handle, packet, known):
    """The full UUID of `handle` when it is a packet record's (its UUID, its own handle, or the resolver's answer),
    else None: by node identity, never by title. `known` caches the resolver's answers for one render."""
    value = handle.strip().strip('"').strip("'")
    if value.lower() in packet:
        return value.lower()
    for uuid, record in packet.items():
        if str(record.get("handle") or "").strip().upper() == value.upper():
            return uuid
    if value not in known:
        known[value] = None
        try:
            reply = json.loads(await wf.call("node", "resolve", {"node_handle": value})) if wf is not None else {}
            candidates = reply.get("candidates") or []
            known[value] = str(reply.get("resolved_uuid") or reply.get("uuid") or
                               (candidates[0].get("uuid") if len(candidates) == 1 else "") or "").lower() or None
        except Exception:  # noqa: BLE001 - an unresolved handle is outside material, rendered (and gapped) as such
            known[value] = None
    return known[value] if known[value] in packet else None


def handoff_texts(rendered: dict) -> tuple[str, str]:
    """(text, outsideText) composed from a tool-mode render's aligned `sections` and `items`: the packet records it
    holds (never one left out or dropped) and the outside material, each in manifest order; "" for an empty side.
    The owner recomposes with it after a ceiling drop (which takes only rows marked packet)."""
    sections, items = rendered.get("sections") or [], rendered.get("items") or []
    inside = [tuple(section) for section, row in zip(sections, items)
              if row.get("packet") and row.get("status") not in ("omitted", "dropped")]
    outside = [tuple(section) for section, row in zip(sections, items)
               if not row.get("packet") and row.get("status") != "dropped"]
    name = rendered.get("name") or "Boom research"
    p = _pack()
    return (p.compose(name, inside, rendered.get("opening") or "") if inside else "",
            p.compose(name + " · gathered outside the packet", outside, OUTSIDE_OPENING) if outside else "")


# @beacon[
#   id=oc-view-research@render_manifest,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Renders ordered oc_pack evidence bodies with whole-note reads and per-item gaps while preserving windows archives saved-query provenance and file hashes; first lifts the boom-local earlier N lines (returned in order, an unknown N a gap) so oc_pack and seat bases stay untouched; with packet_handles (tool mode) marks each item packet or outside by node identity (the resolver, never a title; a window the packet does not carry is outside), returns outsideText beside the packet records' text, and on the direct route leaves a packet item out with the gap reason already in the packet; a bare symbol line is oc_pack's guarded beacon.snippet call, so a long symbol is partial with the GUARDED_SNIPPET reason.,
# ]
async def render_manifest(manifest: str, *, wf=None, name: str = "Boom research", coverage=None, packet_handles=None,
                          offered=None, direct=False, packet_files=()) -> dict:
    """parse_manifest → per-item render_items → compose, without a parked seat.

    Research alone continues after item SystemExit/Exception. oc_pack itself is
    unchanged and still aborts a seat-base build on an item error. File-output
    acknowledgements are gaps, never implicitly loaded files or source bodies.

    `earlier N` lines are lifted out first (lift_earlier) and returned as "earlier", the numbers `offered` (the
    run's thread["offered"]) holds with a stored answer, in order, without duplicates; any other is a gap. The reply
    also carries "gaps" (every gap of this hand-off) and "outsideText" ("" without `packet_handles`).

    `packet_handles` (tool mode: packet_records(packet), or plain UUIDs) marks every item "packet" True when it reads
    a note, whole or a window, that the packet carries (or names one of `packet_files`, the packet's own file), else
    False; "text" is then the packet records only and "outsideText" the rest, both in manifest order (handoff_texts),
    and with `direct` a packet item is not rendered at all: status "omitted", gap reason "already in the packet".
    """
    body, lifted = lift_earlier(manifest)
    try:
        p = _pack()
        parsed = (p.parse_manifest(body, full=True) if not lifted or body.strip() else
                  {"maps": [], "skyview": None, "skyview_note": "", "items": []})
    except (SystemExit, Exception) as error:
        raise ResearchError(f"Research manifest could not be parsed: {error}", manifest=manifest) from error
    stored = {row.get("n"): row for row in offered or [] if isinstance(row, dict)}
    earlier, earlier_gaps, left_out = [], [], []
    for argument in lifted:
        number = int(argument) if re.fullmatch(r"[0-9]+", argument) else None
        if number in earlier:
            continue
        if number in stored and stored[number].get("path"):
            earlier.append(number)
        else:
            earlier_gaps.append({"kind": "earlier", "locator": number if number is not None else argument,
                               "reason": NO_SUCH_EARLIER if number not in stored else
                               "that earlier question's answer is no longer stored"})
    tool = packet_handles is not None
    packet = ({str(key).lower(): value for key, value in packet_handles.items()} if isinstance(packet_handles, dict)
              else {str(key).lower(): {"full": True} for key in packet_handles or []})
    packet_paths = {str(_host_path(str(path))) for path in packet_files or ()}
    known = {}
    ordered = [("ap", handle, "Project Map") for handle in parsed["maps"]]
    if parsed["skyview"]:
        ordered.append(("ap", parsed["skyview"], parsed["skyview_note"] or "SkyView"))
    orienting = len(ordered)  # maps and SkyView frame the evidence; the ceiling guard never drops them
    ordered.extend(parsed["items"])
    owned = None
    connection_error = None
    if wf is None and any(kind not in ("file", "text") for kind, _, _ in ordered):
        try:
            from oc_view import Workflowy

            owned = Workflowy()
            wf = await owned.__aenter__()
        except Exception as error:
            connection_error = f"{type(error).__name__}: {error}"
    sections, items, dependencies, gaps, file_coverages = [], [], [], [], []
    try:
        for order, item in enumerate(ordered, 1):
            kind, locator, note = item
            reads = _ResearchReads(wf)
            row = {"order": order, "kind": kind, "locator": locator, "note": note, "status": "rendered",
                   **({"orientation": True} if order <= orienting else {})}
            if tool:
                read = _note_read(kind, locator)
                uuid = await _identity(wf, read[0], packet, known) if read else None
                row["packet"] = bool(uuid and _covered(packet[uuid], read[1], read[2])) or (
                    kind == "file" and str(_host_path(locator)) in packet_paths)
                if uuid:
                    row["uuid"] = uuid
                if direct and row["packet"]:
                    row.update(status="omitted", reason=ALREADY_IN_PACKET, characters=0, bytes=0, estimatedTokens=0,
                               calls=[], windows=[], full=False)
                    left_out.append({"order": order, "kind": kind, "locator": locator, "reason": ALREADY_IN_PACKET})
                    sections.append(("packet", locator, "", note))
                    items.append(row)
                    continue
            try:
                rendered = await _pack().render_items([item], wf=reads)
                section = rendered[0]
                body = section[2]
                facts = _reply_facts(body)
                row.update(characters=len(body), bytes=len(body.encode("utf-8")),
                           estimatedTokens=math.ceil(len(body) / 4), sha256=facts["sha256"], archived=facts["archived"])
                if facts.get("archiveOrigin"):
                    row["archiveOrigin"] = facts["archiveOrigin"]
                qualifications = []
                if kind == "file":
                    dependency = _file_facts(locator, body)
                    dependencies.append(dependency)
                    row["file"] = dependency
                    facts["pagination"] = dependency.get("pagination") or facts["pagination"]
                    provenance = dependency.get("provenance") or {}
                    if isinstance(provenance, dict) and isinstance(provenance.get("coverage"), dict):
                        file_coverages.append(provenance["coverage"])
                    if dependency.get("provenanceError"):
                        row["provenanceError"] = dependency["provenanceError"]
                        qualifications.append("Saved source provenance could not be read; its metadata remains unknown.")
                    if not dependency["hashMatchesRendered"]:
                        qualifications.append("Source file changed between rendering and hash observation; the two versions are distinguished.")
                if facts["acknowledgementOnly"] or facts["guardOnly"]:
                    raise ValueError("Saved acknowledgement/read-guard stub is not a source body.")
                if facts["guarded"]:
                    qualifications.append(GUARDED_SNIPPET if kind == "symbol" else
                                          "Source read is guarded/truncated; omitted lines are not covered.")
                page = facts["pagination"]
                if page:
                    row["pagination"] = page
                    if page.get("has_more", page.get("hasMore")) is True or page.get("status") == "unknown":
                        qualifications.append("Saved query/report page completeness is partial or unknown.")
                if qualifications:
                    row["status"] = "partial"
                    row["qualifications"] = qualifications
                    gaps.append({"order": order, "kind": kind, "locator": locator, "reason": " ".join(qualifications)})
                sections.append(section)
            except (SystemExit, Exception) as error:
                reason = str(error) or type(error).__name__
                if connection_error and not reads.calls:
                    reason = connection_error
                row.update(status="missing", error=reason, characters=0, bytes=0, estimatedTokens=0)
                gaps.append({"order": order, "kind": kind, "locator": locator, "reason": reason})
                sections.append(("gap", locator, f"Research source gap: {kind} {locator}\n{reason}", note))
            row["calls"] = reads.calls
            row["windows"] = [{"family": call["family"], "verb": call["verb"],
                               **{key: call["params"][key] for key in _WINDOW_KEYS if key in call["params"]}}
                              for call in reads.calls if any(key in call["params"] for key in _WINDOW_KEYS)]
            row["full"] = row["status"] == "rendered" and not row["windows"] and not any(
                call["params"].get("headings_only") for call in reads.calls)
            dependencies.extend(reads.calls)
            items.append(row)
    finally:
        if owned is not None and wf is not None:
            await owned.__aexit__(None, None, None)
    opening = "Selected research evidence in source order; gaps and qualifications are not empty sources."
    if tool:
        text, outside = handoff_texts({"sections": sections, "items": items, "name": name, "opening": opening})
    else:
        text, outside = _pack().compose(name, sections, opening), ""
    merged = copy.deepcopy(coverage or {})
    merged["deterministic"] = copy.deepcopy(coverage or {})
    merged["sourceCoverages"] = copy.deepcopy(file_coverages)
    for key in ("missing", "gaps", "omissions"):
        values = list(merged.get(key) or [])
        for source in file_coverages:
            for value in source.get(key) or []:
                if value not in values:
                    values.append(value)
        merged[key] = values
    merged["missing"] = list(merged.get("missing") or []) + [gap for gap in gaps if items[gap["order"] - 1]["status"] == "missing"]
    merged["gaps"] = list(merged.get("gaps") or []) + gaps
    merged["trimmed"] = bool(merged.get("trimmed") or merged["omissions"] or
                             any(source.get("trimmed") for source in file_coverages) or
                             any(row["windows"] or row["status"] == "partial" for row in items))
    handoff = text + outside
    merged.update(status="partial" if gaps or merged.get("status") == "partial" or merged["missing"] or
                  any(source.get("status") == "partial" for source in file_coverages) else "complete",
                  characters=len(handoff), bytes=len(handoff.encode("utf-8")), estimatedTokens=math.ceil(len(handoff) / 4),
                  selectedItems=sum(row["status"] not in ("missing", "omitted") for row in items), candidateItems=len(items),
                  selectedCharacters=sum(row["characters"] for row in items), selectedBytes=sum(row["bytes"] for row in items),
                  items=[{key: value for key, value in row.items() if key not in ("calls", "file")} for row in items])
    return {"text": text, "items": items, "coverage": merged, "dependencies": dependencies, "manifest": manifest,
            "sections": [list(section) for section in sections], "name": name, "opening": opening,
            "outsideText": outside, "earlier": earlier,
            "gaps": sorted(gaps + left_out, key=lambda gap: gap["order"]) + earlier_gaps}


async def render_handoff(run: dict, manifest: str, packet: dict, *, wf=None) -> dict:
    """The tool-mode render of the gatherer's manifest: the one the owner makes after the gatherer and
    `oc.sh view_run --measure` makes before it finishes, so the two cannot differ. Identity from the packet's records
    (packet_records), the packet's own file, the run's offered earlier questions (thread["offered"]), and its route
    (direct: packet records left out, already in the packet)."""
    scratch = _host_path(str(run["scratch"]))
    return await render_manifest(manifest, wf=wf, name=str(run.get("title") or "Boom research"),
                                 coverage=(packet or {}).get("coverage"), packet_handles=packet_records(packet),
                                 offered=(run.get("thread") or {}).get("offered") or [],
                                 direct=run.get("route") == "direct",
                                 packet_files=[str(scratch / "deterministic-packet.txt")])


def _gathering_action(run, prepared, items):
    """How the selection relates to the deterministic hand-off: whole files approved or a selection (tool mode: the
    gatherer's job, outside or select)."""
    if prepared.get("job"):
        return prepared["job"]
    evidence = [row for row in items if row["kind"] != "text" and row["status"] != "missing"]
    whole = {prepared.get("packetPath"), prepared.get("changesPath")} - {None}
    if evidence and all(row["kind"] == "file" and row["locator"] in whole for row in evidence):
        return "approve"
    return "delta-select" if prepared.get("delta") else "select"


async def _capture_socket(wf, parent, name, content):
    """Capture one boom socket (gatherer, answerer, finder, nudge or trim) with ap_id auto."""
    reply = await wf.call(
        "anchor",
        "point.capture",
        {"parent_handle": parent, "name": name, "content": content, "ap_id": "auto"},
    )
    data = json.loads(reply) if isinstance(reply, str) else reply
    handle = (data.get("detail") or {}).get("ap_id") or data.get("ap_id")
    if data.get("success") is False or not re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", str(handle or "")):
        raise ResearchError("Boom socket capture returned no acknowledged AP-ID.", capture=data)
    return handle


def attempt_key(run_id: str, stage: str, attempt: int) -> str:
    """Stable producer key boom:<run_id>:<stage>:<attempt> for U2-P5 first-input keyed insert."""
    return f"boom:{run_id}:{stage}:{attempt}"


def attempt_folder(scratch: str | Path, stage: str, attempt: int) -> Path:
    """Isolated per-attempt deliverable folder under the run's scratch root."""
    folder = Path(scratch) / "attempts" / f"{stage}-{attempt}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def seat_process_state(session_row: dict[str, Any]) -> str:
    """I-9 process state for a recorded Room session row ('alive' | 'gone' | 'not known')."""
    from engine.state.process import read_process

    proc = session_row.get("process")
    if proc in ("alive", "gone", "not known"):
        return str(proc)
    return read_process(
        session_row.get("pid"),
        session_row.get("pid_start"),
        session_row.get("boot_id"),
    )


def can_retry_seat(session_row: dict[str, Any] | None) -> tuple[bool, str]:
    """Retry gate: Claude/Neon require I-9 process == 'gone'; OpenCode requires a closed row (flag or everyday park)."""
    if session_row is None:
        return True, "no recorded session"
    engine = str(session_row.get("engine") or "").strip().lower()
    if engine in ("claude", "antigravity"):
        proc = seat_process_state(session_row)
        if proc == "gone":
            return True, "process gone"
        return False, f"seat_still_active_before_retry: {engine} process is {proc}"
    if engine == "opencode":
        from engine.room import Room

        if Room.session_is_closed(session_row):
            return True, "close requested" if session_row.get("close_requested_at") is not None else "everyday-parked"
        return False, "seat_still_active_before_retry: opencode row is not closed"
    return False, f"seat_still_active_before_retry: unsupported engine {engine!r}"


def _seat_terminal_end(session_row: dict[str, Any]) -> dict[str, Any] | None:
    """Derive a stage seat's completion strictly from Room.session(S) facts (stop_kind, close_requested_at, I-9)."""
    stop_kind = session_row.get("stop_kind")
    if isinstance(stop_kind, str) and stop_kind.strip():
        phase = "done" if stop_kind in ("done", "completed", "ended", "idle") else "attention"
        return {"phase": phase, "category": stop_kind}
    engine = str(session_row.get("engine") or "").strip().lower()
    if engine in ("claude", "antigravity") and seat_process_state(session_row) == "gone":
        return {"phase": "gone", "category": "process_gone"}
    if engine == "opencode":
        from engine.room import Room

        if Room.session_is_closed(session_row):
            closed_by = "close_requested" if session_row.get("close_requested_at") is not None else "parked_everyday"
            return {"phase": "gone", "category": closed_by}
    return None


def await_stage_seat(sid: str, *, room: Any = None) -> dict[str, Any]:
    """Wait for one recorded stage seat strictly via Room.session(S) + Room.open_state_watch (zero sleep/deadline)."""
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        watch = active_room.open_state_watch() if hasattr(active_room, "open_state_watch") else None
        try:
            while True:
                ans = active_room.session(sid, live=False)
                if _room_error_code(ans) == "not_found":
                    raise ResearchError(f"stage seat missing from Room: {sid}", code="no_session_row")
                _require_room_ok(ans, f"Room.session({sid})")
                data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
                end = _seat_terminal_end(data)
                if end is not None:
                    return end
                if watch is None:
                    raise ResearchError(
                        f"Room.open_state_watch unavailable while awaiting stage seat {sid}",
                        code="room_watch_unavailable",
                    )
                watch.wait()
        finally:
            if watch is not None:
                watch.close()
    finally:
        if owned:
            active_room.store.close()


# @beacon[
#   id=oc-view-research@run_stage_seat,
#   slice_labels=opc-boom,opc-seat-lifecycle,
#   kind=ast,
#   comment=Execute one Boom stage seat with live per-stage Room exclusions, attempt-scoped deliverable folder, producer key boom:<run_id>:<stage>:<attempt>, launcher_exited_before_writeback recovery, I-9/I-8 retry gating, and Room.session/open_state_watch completion observation.,
# ]
async def run_stage_seat(
    run: dict[str, Any],
    role: str,
    *,
    prepare,
    start,
    check,
    wf,
    log: str,
    progress=None,
    room: Any = None,
    start_only: bool = False,
):
    """Run one Boom stage (gatherer, answerer, finder) under Destination 2's execution contract."""
    from engine.room import Room

    run_id = str(run.get("runId") or "run")
    program = None if run.get("programless") else run.get("program")
    rows = run.setdefault("seats", {}).setdefault(role, [])

    async def save(**extra) -> None:
        await _notify(progress, seats=copy.deepcopy({**run["seats"], role: rows}), **extra)

    def _read_session(sid: str) -> dict[str, Any] | None:
        owned = room is None
        active_room = Room.open() if owned else room
        try:
            ans = active_room.session(sid, live=False)
            if _room_error_code(ans) == "not_found":
                return None
            _require_room_ok(ans, f"Room.session({sid})")
            return ans.get("data") if isinstance(ans.get("data"), dict) else None
        finally:
            if owned:
                active_room.store.close()

    while True:
        # Always re-read live exclusions before starting any new stage attempt.
        live_exclusions = read_stage_exclusions(run, room=room)
        run["exclusions"] = list(live_exclusions)

        row = rows[-1] if rows else None

        # Reclaiming owner observes an attempt whose launcher crashed before writing session_id back.
        if row is not None and not row.get("failed") and row.get("startedAt") is not None and not row.get("session"):
            row.update(
                failed=True,
                end={"phase": "gone", "category": "launcher_exited_before_writeback"},
                deliverableError="launcher_exited_before_writeback: owner exited before recording session_id",
            )
            row.setdefault("reasons", []).append("launcher_exited_before_writeback")
            await save()

        if row is None or row.get("failed"):
            # Gate retry on prior recorded seat ending (Claude/Neon process=='gone'; OpenCode close_requested_at).
            if row is not None and row.get("session"):
                prev_sess = await asyncio.to_thread(_read_session, row["session"])
                allowed, why = can_retry_seat(prev_sess)
                if not allowed:
                    raise ResearchError(why, code="seat_still_active_before_retry", seats=run["seats"])
            if len(rows) >= 2:
                detail = "; ".join(
                    f"{r.get('agent')} ended {r.get('end')}: {r.get('deliverableError')}; "
                    + "; ".join(r.get("reasons") or [])
                    for r in rows
                )
                raise ResearchError(
                    f"Boom {role} has no usable deliverable and no next open rung. {detail}",
                    code="stage_exhausted",
                    seats=run["seats"],
                )
            refused = [
                {"agent": r.get("agent"), "model": _model_text(r.get("model")), "variant": r.get("variant")}
                for r in rows
            ]
            requested = run.get(STAGE_LADDERS[role][1]) if not rows else None
            pick = await asyncio.to_thread(
                choose_boom_seat,
                role,
                program=program,
                agent=requested,
                refused=refused,
                room=room,
            )
            attempt = len(rows) + 1
            a_key = attempt_key(run_id, role, attempt)
            a_dir = attempt_folder(run["scratch"], role, attempt)
            agent_name = pick.agent or STAGE_LADDERS[role][2]
            row = {
                "rung": len(rows),
                "attempt": attempt,
                "attemptKey": a_key,
                "attemptDir": str(a_dir),
                "agent": agent_name,
                "model": f"{pick.model}#{pick.variant}" if pick.variant else pick.model,
                "variant": pick.variant,
                "session": None,
                "socket": None,
                "startedAt": None,
                "end": None,
                "deliverable": None,
                "nudged": False,
                "reasons": [],
            }
            await prepare(row, rows[0]["socket"] if rows else None)
            rows.append(row)
            # Record attempt under the owner fence BEFORE dispatch.
            row["startedAt"] = time.time()
            await save(attemptKey=a_key, attemptDir=str(a_dir))

            def allocated(**identity) -> None:
                sid = identity.get("session")
                if sid:
                    row["session"] = sid

            try:
                row["session"] = await asyncio.to_thread(start, row, allocated)
            except (SystemExit, Exception) as error:
                row.setdefault("reasons", []).append(f"{type(error).__name__}: {error}")
                if not row.get("session"):
                    row.update(
                        failed=True,
                        end={"phase": "attention", "category": getattr(error, "code", "start_failed")},
                        deliverableError=f"{type(error).__name__}: {error}",
                    )
                await save()
                continue
            await save()

        if start_only:
            return row, None

        if not row.get("end"):
            end = await asyncio.to_thread(await_stage_seat, row["session"], room=room)
            row["end"] = end
            await save()

        # Read deliverable ONLY from this recorded attempt's folder.
        try:
            value = await check(row)
            row.update(usable=True, deliverableError=None)
        except (OSError, ValueError, ResearchError) as error:
            value = None
            row.update(usable=False, deliverableError=f"{type(error).__name__}: {error}")
        await save()
        if row["usable"]:
            return row, value
        row["failed"] = True
        await save()


def _start_one(
    launch,
    *,
    socket,
    title,
    log_path,
    allocated,
    launcher="oc_view.research",
    default_row="MGR_TOOL.boom",
    attachment=None,
    target=None,
    socket_result=True,
    kind="boom",
    program=None,
    exclusions=(),
    producer_key=None,
):
    """Start one Boom stage seat via oc_seat.start_quick with producer key and scope facts."""
    from engine.state.sessions import native_quick_worker

    extra: dict[str, Any] = {
        key: value
        for key, value in (
            ("attachment", attachment),
            ("target", target),
            ("producer_key", producer_key),
            ("excluded_families", list(exclusions) if exclusions else None),
        )
        if value is not None
    }
    if not socket_result:
        extra["socket_result"] = False
    if not native_quick_worker(launch["agent"]):
        extra.update(model=launch["model"], variant=launch["variant"])
    return _quiet_call(
        log_path,
        seat.start_quick,
        allocated=allocated,
        agent=launch["agent"],
        socket=socket,
        program=program,
        parent_seat=None,
        lookup_conductor=False,
        map_handles=[],
        title=title,
        launcher=launcher,
        default_row=default_row,
        kind=kind,
        **extra,
    )


def _existing_inputs(run: dict) -> dict:
    """Adopt only the owner's explicit same-cycle collect request, never infer it."""
    known = {key: run.get(key) for key in ("sessionId", "gathererSocket", "manifestPath")}
    if not all(known.values()):
        raise ResearchError(
            "Collect-existing research needs this cycle's recorded seat, socket and manifest identities.", **known
        )
    scratch = _host_path(str(run["scratch"]))
    inputs = dict(run.get("gathererInputs") or {})
    packet = str(scratch / "deterministic-packet.txt")
    return {
        "delta": inputs.get("delta", run.get("kind") == "delta"),
        "baselinePath": inputs.get("baselinePath") or packet,
        "packetPath": inputs.get("packetPath") or packet,
        "changesPath": inputs.get("changesPath"),
        **inputs,
        "manifestPath": str(_host_path(str(known["manifestPath"]))),
        "logPath": str(_host_path(str(run.get("logPath") or inputs.get("logPath") or scratch / "gatherer.log"))),
    }


# @beacon[
#   id=oc-view-research@gather_research,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Run the Boom gatherer stage via run_stage_seat with live Room exclusions, attempt-scoped deliverable folders, producer key boom:<run_id>:gatherer:<attempt>, and Room-backed usage accounting.,
# ]
async def gather_research(
    run: dict,
    bundle: dict,
    *,
    base=None,
    packet=None,
    wf=None,
    progress=None,
    target=None,
    room: Any = None,
) -> dict:
    """Run the gatherer stage with isolated attempt folders and live Room exclusions."""
    tools = run.get("tools") if isinstance(run.get("tools"), dict) else None
    log = str(_host_path(str(run["scratch"])) / "gatherer.log")
    _host_path(str(run["scratch"])).mkdir(parents=True, exist_ok=True)
    owned = None
    usage = {"gatherer": {"status": "unavailable", "sessionId": None}, "helpers": []}

    async def report(**updates):
        rows = (updates.get("seats") or run.get("seats") or {}).get("gatherer") or []
        if rows:
            row = rows[-1]
            updates.update(
                sessionId=row["session"],
                gathererSocket=row["socket"],
                manifestPath=row["deliverable"],
                logPath=log,
                gathererInputs=row.get("inputs"),
            )
        run.update(updates)
        await _notify(progress, **updates)

    try:
        if wf is None:
            from oc_view import Workflowy

            owned = Workflowy()
            wf = await owned.__aenter__()

        async def prepare(row, parent):
            a_dir = Path(row["attemptDir"])
            prepared = prepare_research(
                {**run, "scratch": str(a_dir), "gathererAttempt": row["rung"]},
                bundle,
                base=base,
                tools=tools,
            )
            row["deliverable"] = prepared["manifestPath"]
            Path(row["deliverable"]).unlink(missing_ok=True)
            if prepared.get("dossierPath"):
                Path(prepared["dossierPath"]).unlink(missing_ok=True)
            row["socket"] = await _capture_socket(
                wf,
                parent or run.get("gathererParent") or run["result"],
                "🔬 Boom research · " + str(run.get("title") or "program"),
                prepared["prompt"],
            )
            brief = _write(a_dir / "gatherer-brief.md", prepared["prompt"])
            row["inputs"] = {
                **{k: v for k, v in prepared.items() if k not in ("prompt", "attachment")},
                "briefPath": brief,
            }

        def start(row, allocated):
            return _start_one(
                row,
                socket=row["socket"],
                title="Boom research · " + str(run.get("title") or "program"),
                log_path=log,
                allocated=allocated,
                target=target,
                program=(None if run.get("programless") else run.get("program")),
                exclusions=run.get("exclusions") or (),
                producer_key=row["attemptKey"],
                attachment=Path(row["inputs"]["attachmentPath"]).read_text(encoding="utf-8"),
            )

        async def check(row):
            manifest = Path(row["deliverable"]).read_text(encoding="utf-8")
            rendered = (
                await render_handoff(run, manifest, bundle, wf=wf)
                if tools
                else await render_manifest(
                    manifest,
                    wf=wf,
                    name=str(run.get("title") or "Boom research"),
                    coverage=bundle.get("coverage"),
                )
            )
            if not any(
                item["status"] in ("rendered", "partial") and section[2].strip()
                for item, section in zip(rendered["items"], rendered["sections"])
            ):
                raise ResearchError("The manifest renders without usable evidence.")
            return rendered

        await report(phase="gathering")
        row, rendered = await run_stage_seat(
            run,
            "gatherer",
            prepare=prepare,
            start=start,
            check=check,
            wf=wf,
            log=log,
            progress=report,
            room=room,
        )
        sid = row["session"]
        usage = await asyncio.to_thread(_quiet_call, log, _collect_native_usage, sid, room=room)
        launch = {
            **row,
            "requested": run["seats"]["gatherer"][0]["agent"],
            "fallback": row["rung"] > 0,
        }
        investigator = {
            **investigator_of(launch, usage),
            "end": row["end"],
            "reasons": row["reasons"],
            "seats": copy.deepcopy(run["seats"]["gatherer"]),
        }
        if row["end"]["phase"] != "done":
            investigator["researchIncomplete"] = True
        action = _gathering_action(run, row["inputs"], rendered["items"])
        await report(phase="rendering", gatheringAction=action, usage=usage, investigator=investigator)
        recovery = {
            key: run.get(key)
            for key in ("runId", "result", "manifestPath", "logPath", "sessionId", "gathererSocket", "resumeGatherer")
        }
        recovery.update({key: row["inputs"].get(key) for key in ("baselinePath", "packetPath")})
        rendered.update(
            usage=usage,
            sessionId=sid,
            gathererSocket=row["socket"],
            gatheringAction=action,
            artifacts=recovery,
            investigator=investigator,
        )
        return rendered
    except (SystemExit, Exception) as error:
        details = {key: run.get(key) for key in ("sessionId", "gathererSocket", "manifestPath", "logPath", "seats")}
        details.update(usage=usage, **(error.details if isinstance(error, ResearchError) else {}))
        try:
            await _notify(progress, usage=usage, gathererRecovery=details)
        except Exception as receipt_error:
            details["receiptError"] = f"{type(receipt_error).__name__}: {receipt_error}"
        raise ResearchError(str(error) or type(error).__name__, code=getattr(error, "code", None), **details) from error
    finally:
        if owned is not None and wf is not None:
            await owned.__aexit__(None, None, None)


# @beacon[
#   id=oc-view-research@trim_research,
#   slice_labels=opc-boom,opc-addressing,
#   kind=ast,
#   comment=Run one optional trim turn on the recorded gatherer seat via Room.session/open_state_watch completion observation (zero wall-clock deadlines); falls back to deterministic oldest-first drops if unsupported or still over target.,
# ]
async def trim_research(
    run: dict,
    bundle: dict,
    *,
    target_characters: int,
    wf=None,
    progress=None,
    room: Any = None,
) -> dict:
    """Ask the gatherer once to trim its manifest within target_characters, observed strictly via Room."""
    from types import SimpleNamespace

    sid, socket, manifest = run.get("sessionId"), run.get("gathererSocket"), run.get("manifestPath")
    if not (sid and socket and manifest and wf is not None):
        raise ResearchError("The trim turn needs the gatherer's recorded seat, socket, manifest and a source connection.")
    tools = isinstance(run.get("tools"), dict)
    log_path = str(_host_path(str(run.get("logPath") or Path(str(run["scratch"])) / "gatherer.log")))
    rows = run.setdefault("seats", {}).setdefault("gatherer", [])
    if not rows:
        raise ResearchError("The trim turn requires a recorded gatherer attempt row.")
    turn = rows[-1].setdefault("trim", {"session": sid, "socket": run.get("trimSocket"), "end": None, "reasons": []})

    async def save():
        await _notify(progress, seats=copy.deepcopy({**run["seats"], "gatherer": rows}), trimSocket=turn.get("socket"))

    if tools:
        launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
        handed = len(bundle.get("text") or "") + len(bundle.get("outsideText") or "")
        sizes = [
            f"- {row.get('order')}: {row.get('kind')} {row.get('locator')} · {row.get('characters') or 0:,} characters"
            f" · {'from the packet' if row.get('packet') else 'outside the packet'}"
            for row in bundle.get("items") or []
            if row.get("status") not in ("missing", "omitted")
        ]
        content = "\n\n".join([
            "Trim your boom hand-off: the same task, the same manifest file and the same dossier.",
            f"Your manifest {manifest} rendered {handed:,} characters, which with the answering agent's frame is over "
            f"its ceiling. Rewrite that manifest so the hand-off renders to at most {target_characters:,} characters.",
            f"Then measure it again, `bash {launcher} view_run --measure {run['runId']}`, until it fits.",
            "Rendered sizes, in manifest order:\n" + "\n".join(sizes),
            "Then put a one-line receipt under ## Result in this socket.",
        ])
    else:
        sizes = [
            f"- {row.get('order')}: {row.get('kind')} {row.get('locator')} · {row.get('characters') or 0:,} characters"
            for row in bundle.get("items") or []
            if row.get("status") != "missing"
        ]
        content = "\n\n".join([
            "Trim your boom selection: the same task and the same manifest file.",
            f"Your manifest {manifest} rendered {len(bundle.get('text') or ''):,} characters, over its ceiling. "
            f"Rewrite that manifest to at most {target_characters:,} characters.",
            "Rendered sizes, in manifest order:\n" + "\n".join(sizes),
            "Then put a one-line receipt under ## Result in this socket.",
        ])
    try:
        if not turn["socket"]:
            if not seat.backend_supports_resume(sid):
                turn["reasons"].append("Seat engine does not support follow-up turns; skipping trim.")
                await save()
                raise ResearchError("Seat engine does not support follow-up turns; the owner drops oldest-first.", trim=turn)
            turn["socket"] = await _capture_socket(wf, socket, "✂️ Boom trim · " + str(run.get("title") or "program"), content)
            await save()
            args = SimpleNamespace(
                sid=sid, socket=turn["socket"], model=None, variant=None, extend=False,
                check_only=False, force=False, window=None, land_by=None, no_wait=True,
            )
            code = await asyncio.to_thread(_quiet_call, log_path, seat.cmd_resume, args)
            if code:
                turn["reasons"].append(f"Trim resume exit {code}.")
        if not turn["end"]:
            turn["end"] = await asyncio.to_thread(await_stage_seat, sid, room=room)
            await save()
        if turn["end"]["phase"] != "done":
            raise ResearchError(f"The trim turn ended {turn['end']}; the owner drops oldest-first.", trim=turn)
        text = _host_path(str(manifest)).read_text(encoding="utf-8")
    except ResearchError:
        raise
    except (SystemExit, Exception) as error:
        raise ResearchError(f"The trim turn failed: {error}") from error
    if tools:
        frozen = _host_path(str(Path(str(run["scratch"])) / "research-input.json"))
        try:
            packet = json.loads(frozen.read_text(encoding="utf-8"))["packet"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ResearchError(f"The trim turn's packet is not on disk ({frozen}): {error}") from error
        rendered = await render_handoff(run, text, packet, wf=wf)
    else:
        coverage = (bundle.get("coverage") or {}).get("deterministic", bundle.get("coverage"))
        rendered = await render_manifest(text, wf=wf, name=str(run.get("title") or "Boom research"), coverage=coverage)
    if len(rendered.get("text") or "") + len(rendered.get("outsideText") or "") > target_characters:
        raise ResearchError("The trimmed manifest remains over target; the owner drops oldest-first.", trim=turn)
    rendered["trimmed"] = True
    return rendered
