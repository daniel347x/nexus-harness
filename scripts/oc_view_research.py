"""The boom's gatherer and shared seat lifecycle, not a run owner.

Every role uses a typed turn end and the file the boom consumes. Running and unknown re-arm; usable output is used,
labelled incomplete after attention or gone. A clean missing deliverable gets one same-seat nudge; otherwise one
fallback rung is available. Error text is diagnosis only. Claims and native allocation callbacks make restarts
adopt rather than repeat starts. A second seat has its own socket and output path.

gather_research prepares the existing standing or tool brief and inline frame, then renders the manifest through
the owner's render_manifest or render_handoff. At least one usable rendered item is required in both modes. The
named boom_gatherers ladder and one posture snapshot choose seats before spending; explicit agents are rung 0.
The no-Chinese start allow-list and company-facing ladder preserve that named property.

progress(**receipt_updates), sync or async, saves seats plus the existing phase, identity, input, usage and recovery
fields. Native chatter stays in the owned log. 540-second observations re-arm on exits 2 and 5 without a deadline.
The caller still owns account cadence, the sealed writer, publication and scratch cleanup. Saved source provenance
and per-item coverage remain the renderer's facts, not a second freshness probe.
"""
from __future__ import annotations

import asyncio
import copy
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
from types import SimpleNamespace

import agent_catalog
import oc_backend
import oc_common as common
import oc_pack as pack
import oc_seat as seat
import oc_seat_posture as posture
import claude_crunch
from published_source import stable_entry
from seat_turn import TurnEnd, turn_end


DEFAULT_RESEARCH_AGENT = "quick-grok47sub-xhigh"
RESEARCH_AGENT_ENV = "OC_VIEW_RESEARCH_AGENT"
# The no-Chinese rule (--no-chinese, OC_VIEW_NO_CHINESE=1, or a company-facing program below): no Chinese-provider
# model runs for the boom. A company-facing program is read from the engine's durable typed truth (meta_program_truth
# behind prog_meta['engine_typed_migrated_at']), fail-closed; the providers are an allow-list, so a new Chinese
# provider never slips through.
NO_CHINESE_ENV = "OC_VIEW_NO_CHINESE"
COMPANY_HELPER_AGENT = "quick-haiku55-high"
NON_CHINESE_PROVIDERS = ("anthropic", "openai", "xai", "antigravity")
# The gatherer's legwork helpers keep their own CAST rule.
DEFAULT_HELPER_AGENT = "quick-ds41go-flash"
HELPER_AGENT_ENV = "OC_VIEW_HELPER_AGENT"
BOOM_ROLES = {
    "gatherer": ("boom_gatherers", "researchAgent", RESEARCH_AGENT_ENV, DEFAULT_RESEARCH_AGENT),
    "answerer": ("boom_answerers", "answerAgent", "OC_VIEW_ANSWER_AGENT", "quick-opus55-xhigh"),
    "finder": ("helpers", "agent", "OC_VIEW_FIND_AGENT", DEFAULT_HELPER_AGENT),
}
ALREADY_IN_PACKET = "already in the packet"     # a packet record on the direct route: left out of the hand-off
NO_SUCH_EARLIER = "no such earlier question"    # an `earlier N` the run did not offer
# A long `symbol` line's coverage reason: oc_pack's default is beacon.snippet's guarded call (291), a true partial.
GUARDED_SNIPPET = ("Guarded snippet: its head and tail; the elision row names the start_line/end_line that read the "
                   "omitted lines.")
OUTSIDE_OPENING = ("Material the gatherer brought from outside the packet, in its order; gaps and qualifications are "
                   "not empty sources.")
RESEARCH_INCOMPLETE = "Research incomplete"
WAIT_SECONDS = 540  # One existing native wait observation, never a research deadline.
# Dan's headless rule: lengthen timeouts, and add one only where it ends something that otherwise never ends. This is
# that case. A seat whose turn end reads `unknown` without a break (its host cannot settle the turn, e.g. a Neon first
# input it never marks consumed) re-armed WAIT_SECONDS forever: on 12-05/06 four boom answers sat 25-27 h in
# `summarizing`, each with answer.md written, until the Desk stopped their owners ([ap:LG2JNG]). After this long
# unknown, _settled ends the turn as `attention` ("turn end unknown"): a usable deliverable is used, labelled partial;
# otherwise the existing ladder and the one-hour failed-key retry apply. A turn that reads running is never bounded.
UNKNOWN_BOUND_SECONDS = 3 * 3600
UNKNOWN_CATEGORY = "turn end unknown"
_QUICK_AGENT = re.compile(r"quick-[a-zA-Z0-9-]+")
_WINDOW_KEYS = ("start_line", "end_line", "offset", "limit")
_BODY_KEYS = {"text", "body", "note", "content", "rendered", "renderedtext", "currenttext", "account"}


class ResearchError(RuntimeError):
    """A readable adapter failure, with known identities/artifacts for the owner."""

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.details = details


def _registered_quick(agent: str) -> bool:
    return bool(_QUICK_AGENT.fullmatch(agent or "")) and agent_catalog.get_agent(agent) is not None


def non_chinese_model(model) -> bool:
    """True only for an allow-listed provider (`provider/model`, a session's {providerID}, or a bare claude-… id)."""
    if isinstance(model, dict):
        provider = str(model.get("providerID") or "")
    else:
        text = str(model or "").strip()
        provider = text.split("/", 1)[0] if "/" in text else ("anthropic" if text.startswith("claude-") else "")
    return provider in NON_CHINESE_PROVIDERS


def non_chinese_agent(agent) -> bool:
    return _registered_quick(agent) and non_chinese_model(posture.model_of_agent(agent))


class SensitivityUnreadableError(RuntimeError):
    """A company-facing decision that could not be read: an unreadable store, an unmigrated engine_typed gate, an
    ambiguous UUID prefix or a handle-shaped token no durable program truth resolves (FM-1 / FM-10)."""


# @beacon[
#   id=oc-view-research@company_facing,
#   slice_labels=opc-basic,opc-program-core,opc-boom,opc-engage,
#   kind=ast,
#   comment=Fail-closed company-facing owner: empty/None handles answer False without a store read, non-handle slugs are ignored, and every handle-shaped token is resolved by Room.program_sensitivity over durable program truth and its child inheritance; an unreadable store, unmigrated gate, ambiguous prefix or (under the default strict_program=True) any unresolved handle raises SensitivityUnreadableError, never a silent False, and only a distinct non-program target may opt out.,
# ]
def company_facing(*handles, room=None, strict_program: bool = True) -> bool:
    """Whether any handle names a company_restricted program; fail-closed over the typed truth (strict by default)."""
    if all(handle is None or not str(handle).strip() for handle in handles):
        return False
    opened = room
    try:
        if opened is None:
            from engine.room import Room
            opened = Room.open()
        answer = opened.program_sensitivity(*handles, strict_program=strict_program)
    except SensitivityUnreadableError:
        raise
    except Exception as error:  # noqa: BLE001 — any unreadable store becomes the one typed refusal
        raise SensitivityUnreadableError(
            f"company-facing could not be read ({type(error).__name__}: {error})") from None
    finally:
        if room is None and opened is not None:
            try:
                opened.store.close()
            except Exception:  # noqa: BLE001 — a close failure never hides the answer
                pass
    if (not isinstance(answer, dict) or answer.get("error") is not None
            or not isinstance(answer.get("data"), dict)):
        raise SensitivityUnreadableError(
            f"company-facing could not be read ({(answer or {}).get('error') or 'no typed answer'})")
    return bool(answer["data"].get("company_facing"))


def no_chinese_requested(flag=False) -> bool:
    """The caller's --no-chinese, or its OC_VIEW_NO_CHINESE twin (any value but empty/0/false/no/off)."""
    return bool(flag) or (os.environ.get(NO_CHINESE_ENV) or "").strip().lower() not in ("", "0", "false", "no", "off")


# @beacon[
#   id=oc-view-research@run_no_chinese,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Re-derive whether a boom run is under the no-Chinese policy: checks run['noChinese'], then company_facing(program, strict_program=True), then company_facing(target, strict_program=False) for a distinct non-program target.,
# ]
def run_no_chinese(run: dict) -> bool:
    """The owner's own reading: the run record's rule, its PROGRAM's strict rule, or a distinct non-program target's."""
    if bool(run.get("noChinese")):
        return True
    program = run.get("program")
    if program and company_facing(program, strict_program=True):
        return True
    target = run.get("target")
    if target and target != program and company_facing(target, strict_program=False):
        return True
    return False


# @beacon[
#   id=oc-view-research@research_agent_choice,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Resolve the gatherer from explicit or environment choices, the typed boom crunch overlay ladder and posture. Neon is allowed while the Neon start gate is open and skipped when closed. Standing accounts and questions share the choice; unreadable readings retain ladder order or the default.,
# ]
def research_agent_choice(value=None, *, no_chinese=False, tools=False) -> str:
    """Flag, environment, then the first open boom_gatherers rung; tools has the same ladder."""
    return seat_choices("gatherer", value, no_chinese=no_chinese)[0]


# @beacon[
#   id=oc-view-research@seat_choices,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Plan up to two seats from an explicit or environment rung zero, then the typed boom overlay, ordinary engine ladder or built-in default. Neon remains allowed for gatherer and answerer while the Neon start gate is open, skipped when closed, and forbidden for finder. Walls and program rules skip rungs; DeepSeek pools go by room.,
# ]
def seat_choices(role, value=None, *, no_chinese=False, reading=None) -> list[str]:
    """Up to two distinct seats, chosen once from measured walls, the H2 Neon start gate and the named ladder.
    The ladder is the typed boom overlay's replacement, else the ordinary engine ladder, else the role's default."""
    from background_seat_policy import background_role, check_launch, is_neon
    from allocator_providers import deepseek_pools
    name, _, env, default = BOOM_ROLES[role]
    forbid_neon = bool(background_role(role=f"boom {role}"))
    gate_closed = None if forbid_neon else posture.neon_gate_closed()
    if reading is None:
        bands, at, why = ({}, None, None) if posture.disabled() else posture.read_bands()
        ladders, source = ({}, "posture check off") if posture.disabled() else posture.read_ladders()
        if why or (source not in (posture.LADDERS_PAGE, posture.LADDERS_SOURCE) and not posture.disabled()):
            print(f"⚠️ Boom seat reading: {why or source}; using available ladder order.", file=sys.stderr)
    else:
        bands, ladders = reading
    bands, ladders = bands or {}, claude_crunch.ladders(ladders)
    if not posture.helper_rungs(ladders, company_facing=no_chinese, ladder_name=name):
        if not posture.disabled():
            print(f"⚠️ Boom ladder {name} is unreadable; using its built-in default.", file=sys.stderr)
        builtin = COMPANY_HELPER_AGENT if role == "finder" and no_chinese else default
        ladders = {**ladders, name: {"preferred": [builtin]}}
    families, chosen = posture.call_families(), []
    for agent in (value, os.environ.get(env)):
        agent = str(agent or "").strip()
        if agent and _registered_quick(agent):
            try:
                check_launch(agent=agent, role=f"boom {role}")
            except ValueError as error:
                raise ResearchError(str(error)) from None
            if gate_closed and is_neon(agent=agent):
                print(f"⚠️ Explicit boom {role} {agent} skipped: {gate_closed}; using the next open rung.",
                      file=sys.stderr)
                break
            chosen.append(agent)
            if bands.get(posture.family_of(posture.model_of_agent(agent), families)) == "wall":
                print(f"⚠️ Explicit boom {role} {agent} reads wall; starting as asked.", file=sys.stderr)
            break
        if agent:
            print(f"⚠️ Boom {role} {agent!r} is not a registered quick agent; using the next default.", file=sys.stderr)
    closed = frozenset({"neon"}) if gate_closed else frozenset()
    rungs = posture.helper_rungs(ladders, company_facing=no_chinese, ladder_name=name)
    if forbid_neon:
        rungs = [r for r in rungs if not is_neon(agent=r if r.startswith("quick-") else f"quick-{r}",
                                              model=posture.seat_model(r))]
    while len(chosen) < 2:
        remaining = [r for r in rungs if (r if r.startswith("quick-") else "quick-" + r) not in chosen]
        available = {name: {"preferred": remaining}}
        open_rungs = [r for r in remaining
                      if (fam := posture.family_of(posture.seat_model(r), families))
                      and fam not in closed and bands.get(fam) != "wall"]
        first_model = posture.seat_model(open_rungs[0]) if open_rungs else None
        pick = posture.step_down("", closed, available, families, company_facing=no_chinese, ladder_name=name,
                                 model=first_model if posture.family_of(first_model, families) in deepseek_pools()
                                 else None, bands=bands, forbid_neon=forbid_neon)
        if not pick:
            break
        chosen.append(pick.agent)
    if not chosen:
        raise ResearchError(f"No open rung on the boom {name} ladder; nothing started.")
    return chosen


# @beacon[
#   id=oc-view-research@prepare_seats,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Freeze one posture and ladder reading and both up-front role choices before any spend. Preserve saved choices on restart; a pre-lifecycle claimed seat remains rung zero when its snapshot is missing. Unreadable readings warn and use available ladder order or the role default.,
# ]
async def prepare_seats(run, roles, *, progress=None):
    """Freeze role choices once; a legacy claim remains rung zero instead of being rejected by a newer wall."""
    plans = run.setdefault("seatChoices", {})
    missing = [role for role in roles if role not in plans]
    if not missing:
        return
    bands, at, why = ({}, None, None) if posture.disabled() else await asyncio.to_thread(posture.read_bands)
    ladders, source = ({}, "posture check off") if posture.disabled() else await asyncio.to_thread(posture.read_ladders)
    if why or (source not in (posture.LADDERS_PAGE, posture.LADDERS_SOURCE) and not posture.disabled()):
        print(f"⚠️ Boom seat reading: {why or source}; using available ladder order.", file=sys.stderr)
    for role in missing:
        claimed = (run.get("seats") or {}).get(role) or []
        requested = claimed[0]["agent"] if claimed else run.get(BOOM_ROLES[role][1])
        plans[role] = seat_choices(role, requested, no_chinese=run_no_chinese(run),
                                   reading=(bands, ladders))
    await _notify(progress, seatChoices=plans,
                  seatPosture={"bands": bands, "at": at, "warning": why, "ladders": claude_crunch.source(source)})


def crunch_first(role, *, no_chinese=False) -> str | None:
    """The typed boom overlay's first seat for a boom role (an enabled `crunch_overlay:boom` ladder in
    engine.sqlite3), or None when the engine holds none for it. Under the no-Chinese rule only an allow-listed seat
    is offered: the answering agent's crunch seat (Sol) holds on a company-facing program, and a Chinese-provider
    seat never does."""
    rungs = posture.helper_rungs(claude_crunch.ladders({}), ladder_name=BOOM_ROLES[role][0])
    if not rungs:
        return None
    agent = rungs[0] if rungs[0].startswith("quick-") else f"quick-{rungs[0]}"
    return agent if not no_chinese or non_chinese_agent(agent) else None


def helper_agent_choice(value=None, *, no_chinese=False) -> str:
    """The tool-mode gatherer's legwork helper: an explicit name (--helper-agent), else OC_VIEW_HELPER_AGENT, else
    CAST's default quick-ds41go-flash; an unknown name warns and uses the next default. Under the no-Chinese rule it
    is always COMPANY_HELPER_AGENT (quick-haiku55-high), whatever was asked."""
    from background_seat_policy import check_launch
    if no_chinese:
        return COMPANY_HELPER_AGENT
    for name, source in ((value, "helper agent"), (os.environ.get(HELPER_AGENT_ENV), "helper agent")):
        name = (name or "").strip()
        if name and _registered_quick(name):
            try:
                check_launch(agent=name, launcher="oc_view.helper")
            except ValueError as error:
                raise ResearchError(str(error)) from None
            return name
        if name:
            print(f"⚠️  {source} {name!r} is not a registered quick agent; using the next default", file=sys.stderr)
    return DEFAULT_HELPER_AGENT


def research_launch(agent: str) -> dict:
    """Model and level from the native registry or agent file, as start_quick derives them; no second table."""
    native = oc_backend.native_quick_worker(agent)
    model = f"{native['backend']}/{native['model']}" if native else seat.agent_model(agent)
    variant = native["effort"] if native else seat.agent_variant(agent)
    return {"agent": agent, "model": f"{model}#{variant}" if variant else model, "variant": variant}


def _model_text(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.split("#", 1)[0]
    if isinstance(value, dict) and value.get("providerID") and value.get("id"):
        return f"{value['providerID']}/{value['id']}"
    return None


def investigator_of(launch: dict, usage=None) -> dict:
    """The seat that actually started, preferring the session's own model when usage recorded one."""
    gatherer = (usage or {}).get("gatherer") if isinstance(usage, dict) else None
    gatherer = gatherer if isinstance(gatherer, dict) else {}
    return {"agent": launch.get("agent"),
            "model": _model_text(gatherer.get("model")) or _model_text(launch.get("model")),
            "effort": gatherer.get("effort") or launch.get("variant"),
            "requested": launch.get("requested") or launch.get("agent"),
            "fallback": bool(launch.get("fallback")),
            **({"noChinese": True} if launch.get("noChinese") else {}),
            **({"chineseHelpers": launch["chineseHelpers"]} if launch.get("chineseHelpers") else {})}


def investigator_line(info) -> str | None:
    """Render the actual ladder seats and typed incomplete category; their words are diagnosis only."""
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
    if info.get("noChinese"):
        line += "; no Chinese model (the no-Chinese rule)"
    if info.get("chineseHelpers"):
        line += "; ⚠️ yet a helper ran on a Chinese model: " + ", ".join(map(str, info["chineseHelpers"]))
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
    scratch = pack.host_path(str(run["scratch"]))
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
    earlier = pack.host_path(str(earlier_path)).read_text(encoding="utf-8") if earlier_path else ""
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
        + ("No Chinese model may run for this target (the no-Chinese rule). Start a helper only as "
         f"{COMPANY_HELPER_AGENT}, never DeepSeek, GLM, Kimi, Qwen or any other Chinese-provider model, whatever the "
         "usual helper default says. " if run_no_chinese(run) else
         "Useful legwork helpers may follow the harness's current CAST rules. ")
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
    scratch = pack.host_path(str(run["scratch"]))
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
    picks = pack.host_path(str(run["threadFile"])).read_text(encoding="utf-8") if run.get("threadFile") else ""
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
    no_chinese = run_no_chinese(run)
    title = str(run.get("title") or run.get("target") or run.get("program") or "program")
    target = str(run.get("target") or run.get("program"))
    asked = f'"{target}"' if re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", target) else shlex.quote(target)
    launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
    check = f" --check-model {shlex.quote(str(run['checkModel']))}" if run.get("checkModel") else ""
    ask_flags = f"--max 540 --when-idle 300 --check-answer{check}"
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
        + ("No web lookups: this program is company-facing." if no_chinese else
           "Web lookups: only public references, never with program content in the query."),
        "No steers, rulings, direction, acceptance or changes to the target's work: a chained ask is a question to the "
        "Conductor, which decides.",
        "Write only your own scratch artifacts, own socket receipt, permitted helper artifacts and recorded Q&A. "
        + ("No Chinese model may run for this target (the no-Chinese rule). Start a helper only as "
            f"{COMPANY_HELPER_AGENT}, never DeepSeek, GLM, Kimi, Qwen or any other Chinese-provider model, whatever the "
           "usual helper default says. " if no_chinese else
           f"Legwork helpers are welcome for wide reading: start them with `--agent "
           f"{helper_agent_choice(run.get('helperAgent'))}` (CAST's outage fallbacks if it fails to start). ")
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


def _session_usage(sid: str, session=None) -> dict:
    result = {"sessionId": sid, "source": "native own assistant turns", "status": "unavailable",
              "input": None, "output": None, "reasoning": None, "cache_read": None, "cache_write": None,
              "cost": None, "turns": None, "account": None, "model": None, "effort": None}
    try:
        session = common.oc_session(sid) if session is None else session
        messages = common.oc_messages(sid)
        own, inherited = common.split_session_turns(session, messages)
        metadata = session.get("metadata") or {}
        result.update(model=session.get("model") or metadata.get("model"),
                      effort=session.get("variant") or metadata.get("variant"),
                      account=session.get("account") or metadata.get("account"), turns=len(own),
                      inheritedTurnsExcluded=len(inherited), messageIds=[m.get("id") for m in own])
        if not own:
            result["error"] = "No own assistant turns with usage are available; no zero spend is claimed."
            return result
        for key in ("input", "output", "reasoning", "cache_read", "cache_write", "cost"):
            values = []
            for message in own:
                tokens = message.get("tokens") or {}
                cache = tokens.get("cache") or {}
                value = (message.get("cost") if key == "cost" else cache.get(key[6:]) if key.startswith("cache_")
                         else tokens.get(key))
                values.append(value)
            if all(_number(value) for value in values):
                result[key] = sum(values)
        result["status"] = "available" if all(result[key] is not None for key in
                                                ("input", "output", "reasoning", "cache_read", "cache_write", "cost")) else "partial"
        if result["status"] == "partial":
            result["error"] = "Some native counters are unavailable; unknown amounts remain null."
    except Exception as error:
        result["error"] = str(error) or type(error).__name__
    return result


def _collect_native_usage(sid: str) -> dict:
    usage = {"gatherer": _session_usage(sid), "helpers": [],
             "helpersCoverage": "Observed OpenCode parent/parent-seat descendants; other runtime helper usage is not verified."}
    try:
        sessions = common.oc_sessions()
        parents, seen = {sid}, {sid}
        while parents:
            children = [session for session in sessions if session.get("id") not in seen and
                        (session.get("parentID") in parents or
                         (session.get("metadata") or {}).get("parent_seat") in parents)]
            parents = {session["id"] for session in children if session.get("id")}
            seen.update(parents)
            usage["helpers"].extend(_session_usage(session["id"], session) for session in children if session.get("id"))
    except Exception as error:
        usage["helpersError"] = str(error) or type(error).__name__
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
    file = pack.host_path(path)
    raw = file.read_bytes()
    facts = {"kind": "file", "path": str(file), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
             "modifiedAtNs": file.stat().st_mtime_ns,
             "renderedSha256": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
             "hashMatchesRendered": _lf(raw.decode("utf-8", errors="replace")) == rendered}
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
    return (pack.compose(name, inside, rendered.get("opening") or "") if inside else "",
            pack.compose(name + " · gathered outside the packet", outside, OUTSIDE_OPENING) if outside else "")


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
        parsed = (pack.parse_manifest(body, full=True) if not lifted or body.strip() else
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
    packet_paths = {str(pack.host_path(str(path))) for path in packet_files or ()}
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
            owned = common.Workflowy()
            wf = await owned.__aenter__()
        except Exception as error:
            connection_error = str(error) or type(error).__name__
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
                    kind == "file" and str(pack.host_path(locator)) in packet_paths)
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
                rendered = await pack.render_items([item], wf=reads)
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
        text, outside = pack.compose(name, sections, opening), ""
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
    scratch = pack.host_path(str(run["scratch"]))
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
    """Capture one boom socket (gatherer, answerer, finder, nudge or trim) with record_kind socket and ap_id auto."""
    reply = await wf.call("anchor", "point.capture", {"parent_handle": parent, "name": name,
                                                    "content": content, "ap_id": "auto", "record_kind": "socket"})
    data = json.loads(reply) if isinstance(reply, str) else reply
    handle = (data.get("detail") or {}).get("ap_id") or data.get("ap_id")
    if data.get("success") is False or not re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", str(handle or "")):
        raise ResearchError("Boom socket capture returned no acknowledged AP-ID.", capture=data)
    return handle


def _session_on_socket(row):
    """The claimed socket's backend identity, or proved absence; unreadable discovery raises, never means absent."""
    backend = seat.seat_backend(row["agent"], None)
    if backend == "claude":
        found = seat.oc_claude.sessions_on_socket(row["socket"])
    elif backend == "antigravity":
        found = seat.oc_agy.sessions_on_socket(row["socket"])
    else:
        found = [s for s in common.oc_sessions()
                 if oc_backend.same_socket((s.get("metadata") or {}).get("socket"), row["socket"])]
    return (found[0].get("id") or found[0].get("execution_id")) if found else None


# @beacon[
#   id=oc-view-research@_settled,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The boom's one turn waiter: a typed done attention or gone closes the turn; a live phase re-arms without limit; an unknown turn end re-arms only until it has read unknown without a break for UNKNOWN_BOUND_SECONDS (unknownSince on the row survives an owner restart and clears on any live reading), then ends the turn as attention with category "turn end unknown" so the deliverable check, the ladder and the one-hour retry decide.,
# ]
async def _settled(row, log, save, *, seconds=WAIT_SECONDS, rearm=True):
    """Typed turn_end phase (`done`, `attention`, `gone`) closes a turn; a live phase re-arms without a decision.
    An `unknown` phase re-arms too, until it has read unknown without a break for UNKNOWN_BOUND_SECONDS (counted from
    the row's unknownSince, which a live reading clears): then the turn ends as `attention` with category
    UNKNOWN_CATEGORY, the one end this waiter decides itself (the bound's comment says why)."""
    while True:
        try:
            code = await asyncio.to_thread(_quiet_call, log, seat.wait_any, row["session"], seconds)
        except (SystemExit, Exception) as error:
            code = None
            row["waitError"] = str(error) or type(error).__name__
        turn = await asyncio.to_thread(turn_end, row["session"])
        now = time.time()
        row["observed"] = {"phase": turn.phase, "at": now, "waitExit": code, "reasons": list(turn.reasons)}
        if turn.phase == "unknown" and now - row.setdefault("unknownSince", now) >= UNKNOWN_BOUND_SECONDS:
            hours = (now - row["unknownSince"]) / 3600
            reason = (f"Its turn end read unknown for {hours:.1f} h without a break (last wait exit {code}); the boom "
                      f"stopped waiting after {UNKNOWN_BOUND_SECONDS // 3600} h.")
            turn = TurnEnd("attention", error={"category": UNKNOWN_CATEGORY, "text": reason}, reasons=(reason,))
        elif turn.live:
            row.pop("unknownSince", None)  # a live reading breaks the unknown stretch; a settled one keeps its record
        if turn.phase in ("done", "attention", "gone"):
            reasons = list(row.get("reasons") or [])
            row.update(end={"phase": turn.phase, "category": (turn.error or {}).get("category")},
                       reasons=reasons + [r for r in turn.reasons if r not in reasons],
                       error=(turn.error or {}).get("text"))
            if row["error"] and row["error"] not in row["reasons"]:
                row["reasons"].append(row["error"])
            await save()
            return turn
        await save()
        if not rearm:
            return None
        if code is None:
            await asyncio.sleep(5)


# @beacon[
#   id=oc-view-research@seat_lifecycle,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=One lifecycle for every boom role: claim before start and adopt on restart; wait for a typed turn end then check the consumed deliverable. A typed pre-spawn neon_gate_closed refusal fails that rung immediately and moves to the next open rung without waiting or socket reconciliation. Use usable output including labelled attention or gone; nudge a clean missing deliverable once on the same seat with a socket-kind child when its backend supports follow-ups (else record the capability fact without creating a nudge socket and move on); otherwise move once to the next open rung. Silence and a live turn are recorded only; an unknown turn end is recorded until _settled's bound ends it as attention (turn end unknown); error words never choose an action.,
# ]
async def seat_lifecycle(run, role, *, prepare, start, check, wf, log, progress=None,
                         seconds=WAIT_SECONDS, rearm=True, start_only=False):
    """The design's four rows; callbacks only prepare a role's files, start its seat and read its deliverable."""
    await prepare_seats(run, [role], progress=progress)
    rows = run.setdefault("seats", {}).setdefault(role, [])

    async def save():
        await _notify(progress, seats=copy.deepcopy({**run["seats"], role: rows}))

    while True:
        row = rows[-1] if rows else None
        if row is None or row.get("failed"):
            choices = run["seatChoices"][role]
            if len(rows) >= min(2, len(choices)):
                detail = "; ".join(f"{r['agent']} ended {r.get('end')}: {r.get('deliverableError')}; "
                                   + "; ".join(r.get("reasons") or []) for r in rows)
                raise ResearchError(f"Boom {role} has no usable deliverable and no next open rung. {detail}", seats=run["seats"])
            row = {"rung": len(rows), **research_launch(choices[len(rows)]), "session": None, "socket": None,
                   "startedAt": None, "end": None, "deliverable": None, "nudged": False, "reasons": []}
            await prepare(row, rows[0]["socket"] if rows else None)
            rows.append(row)
            await save()  # the claim precedes every start
        if not row["session"] and not row.get("failed"):
            if row["startedAt"] is not None:  # a restarted owner must adopt, never repeat the claimed start
                try:
                    row["session"] = await asyncio.to_thread(_session_on_socket, row)
                except (SystemExit, Exception) as error:
                    row["observed"] = {"phase": "unknown", "at": time.time(), "error": str(error)}
                    await save()
                    if not rearm:
                        return None
                    await asyncio.sleep(5)
                    continue
                if not row["session"]:
                    row.update(failed=True, end={"phase": "gone", "category": "start failed"},
                               deliverableError="No session on its claimed socket.")
                    await save()
                    continue
            else:
                if run_no_chinese(run) and not non_chinese_model(row["model"]):
                    raise ResearchError(f"{row['agent']} ({row['model']}) is not allowed under the no-Chinese rule; not started.")
                row["startedAt"] = time.time()
                await save()
                loop = asyncio.get_running_loop()

                def allocated(**identity):
                    row["session"] = identity["session"]
                    asyncio.run_coroutine_threadsafe(save(), loop).result()

                try:
                    row["session"] = await asyncio.to_thread(start, row, allocated)
                except (SystemExit, Exception) as error:
                    row["reasons"].append(str(error) or type(error).__name__)
                    if getattr(error, "code", None) == "neon_gate_closed" and not row["session"]:
                        row.update(failed=True, end={"phase": "attention", "category": "neon_gate_closed"},
                                   deliverableError=str(error) or "Neon start gate is closed.")
                    await save()
                    continue  # known session is waited; otherwise reconcile the socket before any fallback
                await save()
        if start_only:
            return row, None
        if not row["end"]:
            if seconds <= 0 or await _settled(row, log, save, seconds=seconds, rearm=rearm) is None:
                return None
        try:
            value = await check(row)
            row.update(usable=True, deliverableError=None)
        except (OSError, ValueError, ResearchError) as error:
            value = None
            row.update(usable=False, deliverableError=str(error) or type(error).__name__)
        await save()
        if row["usable"]:
            return row, value  # done uses it; attention or gone uses it labelled incomplete by the caller
        if row["end"]["phase"] == "done" and not row["nudged"]:
            if not seat.backend_supports_resume(row["session"]):
                backend = seat.session_backend(row["session"])
                row["resumeCapability"] = {"backend": backend, "supported": False}
                row["reasons"].append(f"Backend {backend} does not support follow-up turns; skipping nudge.")
                row["failed"] = True
                await save()
                continue
            prefix = {"gatherer": "🔬 Boom research", "answerer": "🧰 Boom answer", "finder": "✍️ Boom finder"}[role]
            row["nudgeSocket"] = await _capture_socket(
                wf, row["socket"], prefix + " · finish the deliverable",
                f"Your {role} deliverable at {row['deliverable']} is missing or unusable "
                f"({row['deliverableError']}). Write it now. The task and output paths are unchanged.")
            row.update(nudged=True, end=None)
            await save()  # a restart collects this seat rather than sending this turn twice
            args = SimpleNamespace(sid=row["session"], socket=row["nudgeSocket"], model=None, variant=None,
                                   extend=False, check_only=False, force=True, window=None, land_by=None,
                                   no_wait=True, timeout=WAIT_SECONDS)
            try:
                code = await asyncio.to_thread(_quiet_call, log, seat.cmd_resume, args)
                if code:
                    row["reasons"].append(f"Nudge resume exit {code}.")
            except (SystemExit, Exception) as error:
                row["reasons"].append(str(error) or type(error).__name__)
            await save()
            continue
        row["failed"] = True
        await save()


def _start_one(launch, *, socket, title, log_path, allocated, launcher="oc_view.research", default_row="MGR_TOOL.boom",
               attachment=None, target=None, socket_result=True, kind="boom"):
    """One registered boom or finder start; background_seat_policy still gates non-boom roles such as finder."""
    from background_seat_policy import check_launch
    try:
        check_launch(agent=launch["agent"], model=launch.get("model"), launcher=launcher, row=default_row)
    except ValueError as error:
        raise ResearchError(str(error)) from None
    extra = {key: value for key, value in (("attachment", attachment), ("target", target)) if value is not None}
    if not socket_result:
        extra["socket_result"] = False
    if not oc_backend.native_quick_worker(launch["agent"]):
        extra.update(model=launch["model"], variant=launch["variant"])
    return _quiet_call(log_path, seat.start_quick, allocated=allocated, agent=launch["agent"], socket=socket,
                       program=None, parent_seat=None, lookup_conductor=False, map_handles=[], title=title, launcher=launcher,
                       default_row=default_row, kind=kind, **extra)


def _existing_inputs(run: dict) -> dict:
    """Adopt only the owner's explicit same-cycle collect request, never infer it."""
    known = {key: run.get(key) for key in ("sessionId", "gathererSocket", "manifestPath")}
    if not all(known.values()):
        raise ResearchError("Collect-existing research needs this cycle's recorded seat, socket and manifest identities.", **known)
    scratch = pack.host_path(str(run["scratch"]))
    inputs = dict(run.get("gathererInputs") or {})
    packet = str(scratch / "deterministic-packet.txt")
    return {"delta": inputs.get("delta", run.get("kind") == "delta"), "baselinePath": inputs.get("baselinePath") or packet,
            "packetPath": inputs.get("packetPath") or packet, "changesPath": inputs.get("changesPath"),
            **inputs, "manifestPath": str(pack.host_path(str(known["manifestPath"]))),
            "logPath": str(pack.host_path(str(run.get("logPath") or inputs.get("logPath") or scratch / "gatherer.log")))}


# @beacon[
#   id=oc-view-research@gather_research,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Gather through the shared boom seat lifecycle in both modes. Claim and adopt each ladder seat (each socket captured as record_kind socket); require the owner's manifest render to contain usable evidence, nudge once on a clean missing hand-off and fall back once on failure. A second seat has its own socket manifest and dossier. Return rendered evidence usage and typed incomplete provenance; words never decide success.,
# ]
async def gather_research(run: dict, bundle: dict, *, base=None, packet=None, wf=None, progress=None,
                          target=None) -> dict:
    """The existing briefs and renderer, with one typed lifecycle for standing accounts and questions."""
    tools = run.get("tools") if isinstance(run.get("tools"), dict) else None
    log = str(pack.host_path(str(run["scratch"])) / "gatherer.log")
    pack.host_path(str(run["scratch"])).mkdir(parents=True, exist_ok=True)
    owned = None
    usage = {"gatherer": {"status": "unavailable", "sessionId": None}, "helpers": []}

    async def report(**updates):
        rows = (updates.get("seats") or run.get("seats") or {}).get("gatherer") or []
        if rows:
            row = rows[-1]
            updates.update(sessionId=row["session"], gathererSocket=row["socket"], manifestPath=row["deliverable"],
                           logPath=log, gathererInputs=row["inputs"])
        run.update(updates)
        await _notify(progress, **updates)

    try:
        if wf is None:
            owned = common.Workflowy()
            wf = await owned.__aenter__()
        if run.get("resumeGatherer") and not (run.get("seats") or {}).get("gatherer"):
            inputs = _existing_inputs(run)  # adopt pre-lifecycle receipts as well
            legacy_agent = (run.get("investigator") or {}).get("agent") or run.get("researchAgent") or DEFAULT_RESEARCH_AGENT
            run.setdefault("seats", {})["gatherer"] = [{
                "rung": 0, **research_launch(legacy_agent),
                "session": run["sessionId"], "socket": run["gathererSocket"], "startedAt": time.time(),
                "end": None, "deliverable": inputs["manifestPath"], "inputs": inputs, "nudged": False, "reasons": []}]

        async def prepare(row, parent):
            prepared = prepare_research({**run, "gathererAttempt": row["rung"]}, bundle, base=base, tools=tools)
            row["deliverable"] = prepared["manifestPath"]
            Path(row["deliverable"]).unlink(missing_ok=True)
            if prepared.get("dossierPath"):
                Path(prepared["dossierPath"]).unlink(missing_ok=True)
            row["socket"] = await _capture_socket(wf, parent or run.get("gathererParent") or run["result"],
                                                "🔬 Boom research · " + str(run.get("title") or "program"),
                                                prepared["prompt"])
            brief = _write(pack.host_path(str(run["scratch"])) / f"gatherer-brief-{row['rung']}.md", prepared["prompt"])
            row["inputs"] = {**{k: v for k, v in prepared.items() if k not in ("prompt", "attachment")}, "briefPath": brief}

        def start(row, allocated):
            return _start_one(row, socket=row["socket"], title="Boom research · " + str(run.get("title") or "program"),
                              log_path=log, allocated=allocated, target=target,
                              attachment=Path(row["inputs"]["attachmentPath"]).read_text(encoding="utf-8"))

        async def check(row):
            manifest = Path(row["deliverable"]).read_text(encoding="utf-8")
            rendered = (await render_handoff(run, manifest, bundle, wf=wf) if tools else
                        await render_manifest(manifest, wf=wf, name=str(run.get("title") or "Boom research"),
                                              coverage=bundle.get("coverage")))
            if not any(item["status"] in ("rendered", "partial") and section[2].strip()
                       for item, section in zip(rendered["items"], rendered["sections"])):
                raise ResearchError("The manifest renders without usable evidence.")
            return rendered

        await report(phase="gathering")
        row, rendered = await seat_lifecycle(run, "gatherer", prepare=prepare, start=start, check=check,
                                            wf=wf, log=log, progress=report)
        sid = row["session"]
        usage = await asyncio.to_thread(_quiet_call, log, _collect_native_usage, sid)
        launch = {**row, "requested": run["seats"]["gatherer"][0]["agent"], "fallback": row["rung"] > 0,
                  "noChinese": run_no_chinese(run)}
        if run_no_chinese(run):
            launch["chineseHelpers"] = [h.get("sessionId") for h in usage.get("helpers") or []
                                       if h.get("model") and not non_chinese_model(h["model"])]
        investigator = {**investigator_of(launch, usage), "end": row["end"], "reasons": row["reasons"],
                        "seats": copy.deepcopy(run["seats"]["gatherer"])}
        if row["end"]["phase"] != "done":
            investigator["researchIncomplete"] = True
        action = _gathering_action(run, row["inputs"], rendered["items"])
        await report(phase="rendering", gatheringAction=action, usage=usage, investigator=investigator)
        recovery = {key: run.get(key) for key in ("runId", "result", "manifestPath", "logPath", "sessionId",
                                                 "gathererSocket", "resumeGatherer")}
        recovery.update({key: row["inputs"].get(key) for key in ("baselinePath", "packetPath")})
        rendered.update(usage=usage, sessionId=sid, gathererSocket=row["socket"], gatheringAction=action,
                        artifacts=recovery, investigator=investigator)
        return rendered
    except (SystemExit, Exception) as error:
        details = {key: run.get(key) for key in ("sessionId", "gathererSocket", "manifestPath", "logPath", "seats")}
        details.update(usage=usage, **(error.details if isinstance(error, ResearchError) else {}))
        try:
            await _notify(progress, usage=usage, gathererRecovery=details)
        except Exception as receipt_error:
            details["receiptError"] = str(receipt_error) or type(receipt_error).__name__
        raise ResearchError(str(error) or type(error).__name__, **details) from error
    finally:
        if owned is not None and wf is not None:
            await owned.__aexit__(None, None, None)


# @beacon[
#   id=oc-view-research@trim_research,
#   slice_labels=opc-boom,opc-addressing,
#   kind=ast,
#   comment=The ceiling's one trim turn is recorded under the same gatherer row and uses the shared typed turn waiter when the seat's backend supports follow-ups (capturing a socket-kind child; else records the capability fact without creating a trim socket and returns directly to the owner's oldest-first drops). Re-render and check the target; attention gone or oversize returns directly to the owner's oldest-first drops, spending no nudge or fallback because the original manifest is already usable. Both modes retain their briefs and authoritative renders, resolving scripts/oc.sh via published_source.stable_entry.,
# ]
async def trim_research(run: dict, bundle: dict, *, target_characters: int, wf=None, progress=None) -> dict:
    """Ask the same gatherer once to rewrite its manifest within `target_characters` of rendered evidence.

    A trim spends no nudge or fallback: the original manifest is already usable ([ap:2NMEPF]).
    Tool mode (`run["tools"]`; `bundle` is its render_handoff result): the target covers the whole hand-off (its
    packet selection and its outside material, "text" plus "outsideText"), the turn is worded for the gatherer's
    tool-mode job, and the rewritten manifest is rendered again by render_handoff with the frozen packet."""
    sid, socket, manifest = run.get("sessionId"), run.get("gathererSocket"), run.get("manifestPath")
    if not (sid and socket and manifest and wf is not None):
        raise ResearchError("The trim turn needs the gatherer's recorded seat, socket, manifest and a source connection.")
    tools = isinstance(run.get("tools"), dict)
    log_path = str(pack.host_path(str(run.get("logPath") or Path(str(run["scratch"])) / "gatherer.log")))
    rows = run.setdefault("seats", {}).setdefault("gatherer", [])
    if not rows:  # a receipt created before the lifecycle was introduced
        rows.append({"rung": 0, **research_launch(run.get("researchAgent") or DEFAULT_RESEARCH_AGENT),
                     "session": sid, "socket": socket, "startedAt": time.time(), "end": {"phase": "done", "category": None},
                     "deliverable": manifest, "nudged": False, "reasons": [], "inputs": run.get("gathererInputs") or {}})
    turn = rows[-1].setdefault("trim", {"session": sid, "socket": run.get("trimSocket"), "end": None, "reasons": []})

    async def save():
        await _notify(progress, seats=copy.deepcopy({**run["seats"], "gatherer": rows}), trimSocket=turn.get("socket"))
    if tools:
        launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
        handed = len(bundle.get("text") or "") + len(bundle.get("outsideText") or "")
        sizes = [f"- {row.get('order')}: {row.get('kind')} {row.get('locator')} · {row.get('characters') or 0:,} characters"
                 f" · {'from the packet' if row.get('packet') else 'outside the packet'}"
                 for row in bundle.get("items") or [] if row.get("status") not in ("missing", "omitted")]
        content = "\n\n".join([
            "Trim your boom hand-off: the same task, the same manifest file and the same dossier.",
            f"Your manifest {manifest} rendered {handed:,} characters (your packet selection and your outside material "
            "together), which with the answering agent's frame is over its ceiling. Rewrite that manifest, and your "
            f"dossier where it is the large part, so the hand-off renders to at most {target_characters:,} characters: "
            "drop or window the least necessary items, or summarize them in your dossier (labelled as yours, with the "
            "handles they cover), and keep whole what the question turns on. Gather, never answer.",
            f"Then measure it again, `bash {launcher} view_run --measure {run['runId']}`, until it fits.",
            "Rendered sizes, in manifest order:\n" + "\n".join(sizes),
            "Then put a one-line receipt under ## Result in this socket."])
    else:
        sizes = [f"- {row.get('order')}: {row.get('kind')} {row.get('locator')} · {row.get('characters') or 0:,} characters"
                 for row in bundle.get("items") or [] if row.get("status") != "missing"]
        content = "\n\n".join([
            "Trim your boom selection: the same task and the same manifest file.",
            f"Your manifest {manifest} rendered {len(bundle.get('text') or ''):,} characters, which with the writer's frame "
            f"is over its ceiling. Rewrite that manifest so it renders to at most {target_characters:,} characters: drop or "
            "window the least necessary items and keep the most important evidence. Select, never answer.",
            "Rendered sizes, in manifest order:\n" + "\n".join(sizes),
            "Then put a one-line receipt under ## Result in this socket."])
    try:
        if not turn["socket"]:
            if not seat.backend_supports_resume(sid):
                backend = seat.session_backend(sid)
                turn["resumeCapability"] = {"backend": backend, "supported": False}
                turn["reasons"].append(f"Backend {backend} does not support follow-up turns; skipping trim.")
                await save()
                raise ResearchError(f"Backend {backend} does not support follow-up turns; the owner drops oldest-first.",
                                    trim=turn)
            turn["socket"] = await _capture_socket(wf, socket, "✂️ Boom trim · " + str(run.get("title") or "program"), content)
            await save()  # claim before resume; a restarted owner collects, never repeats the turn
            args = SimpleNamespace(sid=sid, socket=turn["socket"], model=None, variant=None, extend=False,
                                   check_only=False, force=False, window=None, land_by=None,
                                   no_wait=True, timeout=WAIT_SECONDS)
            try:
                code = await asyncio.to_thread(_quiet_call, log_path, seat.cmd_resume, args)
                if code:
                    turn["reasons"].append(f"Trim resume exit {code}.")
            except (SystemExit, Exception) as error:
                turn["reasons"].append(str(error) or type(error).__name__)
        if not turn["end"]:
            await _settled(turn, log_path, save)
        # Conductor's reading [ap:2NMEPF]: an already usable manifest needs deterministic drops, not another seat.
        if turn["end"]["phase"] != "done":
            raise ResearchError(f"The trim turn ended {turn['end']}; the owner drops oldest-first.", trim=turn)
        text = pack.host_path(str(manifest)).read_text(encoding="utf-8")
    except ResearchError:
        raise
    except (SystemExit, Exception) as error:
        raise ResearchError(f"The trim turn failed: {error}") from error
    if tools:
        frozen = pack.host_path(str(Path(str(run["scratch"])) / "research-input.json"))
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
