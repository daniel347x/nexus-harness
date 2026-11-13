"""The boom's gatherer: visible evidence selection for any build over the budget (or --research), not a run owner.

``gather_research(run, bundle, packet=None, wf=None, progress=None)`` is the async
adapter used by oc_view_run. It prepares host-readable inputs, captures a child
socket below the owner's research answer AP, starts one registered quick seat
(default ``quick-grok47sub-high``; model and level come from that agent's file),
and renders its file manifest through oc_pack. It never writes an
account, publishes an answer, owns a cache, or decides whether research is due.
The caller still supplies orientation, the prior model account, current material
and the effective hint to the one sealed writer. Under the no-Chinese rule (the
run's --no-chinese, or a company-facing program in NO_CHINESE_PROGRAMS) no
Chinese-provider model starts: a Grok refusal falls back to Haiku, not GLM.

The optional callback is called as ``progress(**receipt_updates)``; synchronous
and async callbacks are accepted. Updates include phase, gathererSocket,
manifestPath, logPath, gathererInputs, gatheringAction, usage, failure
gathererRecovery, and the actual sessionId as soon as start_quick announces it,
before prompt delivery finishes. ``run['resumeGatherer'] is True`` explicitly
collects the recorded seat/socket/manifest without rewriting its input files;
the owner clears that flag and old identities before a new fullOwed cycle.
Native launch/wait chatter goes only to the owned log. A wait's
540-second observation window is rearmed on exit 2 without a total research
deadline. Native idle is not account/publication readiness.

Packet dictionaries carry self-contained text plus hint, manifest, items,
coverage and dependencies. Saved manifest files may have a sibling
``<file>.provenance.json`` recording source/query parameters, windows, clocks,
archive origin and paging; these facts are carried forward, not probed for
freshness. ResearchError.details retains useful run/seat/file recovery facts.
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
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import oc_common as common
import oc_pack as pack
import oc_seat as seat


DEFAULT_RESEARCH_AGENT = "quick-grok47sub-high"
RESEARCH_AGENT_ENV = "OC_VIEW_RESEARCH_AGENT"
# A Grok start refusal falls back here once. Never the CAST row's Sol fallback.
GROK_START_FALLBACK = "quick-glm53sub-high"
# The no-Chinese rule (--no-chinese, OC_VIEW_NO_CHINESE=1, or a program below): no Chinese-provider model runs for
# the boom. Company-facing programs carry it automatically, whoever starts the boom (CAST [ap:DDXU5A]'s exception):
# root AP core -> root UUID. The providers are an allow-list, so a new Chinese provider never slips through.
NO_CHINESE_PROGRAMS = {"SWSMP1": "8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44"}  # Sample Swarm
NO_CHINESE_ENV = "OC_VIEW_NO_CHINESE"
NO_CHINESE_FALLBACK = "quick-haiku55-high"  # a Grok start refusal under the rule; CAST's company-facing helper
NON_CHINESE_PROVIDERS = ("anthropic", "openai", "xai")
WAIT_SECONDS = 540  # One existing native wait observation, never a research deadline.
_QUICK_AGENT = re.compile(r"quick-[a-zA-Z0-9-]+")
_START_REFUSAL = re.compile(r"\b(?:429|402|500|502|503|504)\b")
_WINDOW_KEYS = ("start_line", "end_line", "offset", "limit")
_BODY_KEYS = {"text", "body", "note", "content", "rendered", "renderedtext", "currenttext", "account"}


class ResearchError(RuntimeError):
    """A readable adapter failure, with known identities/artifacts for the owner."""

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.details = details


def _registered_quick(agent: str) -> bool:
    return bool(_QUICK_AGENT.fullmatch(agent or "")) and (seat.REPO / "agents" / "agent" / f"{agent}.md").is_file()


def non_chinese_model(model) -> bool:
    """True only for an allow-listed provider (`provider/model`, a session's {providerID}, or a bare claude-… id)."""
    if isinstance(model, dict):
        provider = str(model.get("providerID") or "")
    else:
        text = str(model or "").strip()
        provider = text.split("/", 1)[0] if "/" in text else ("anthropic" if text.startswith("claude-") else "")
    return provider in NON_CHINESE_PROVIDERS


def non_chinese_agent(agent) -> bool:
    return _registered_quick(agent) and non_chinese_model(seat.agent_model(agent))


def company_facing(*handles) -> bool:
    """Whether any handle (an [ap:CORE], a bare core, the root UUID or its 8-hex segment) names a NO_CHINESE_PROGRAMS root."""
    for handle in handles:
        value = str(handle or "").strip()
        core = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]", value)
        value = core.group(1) if core else value
        for key, uuid in NO_CHINESE_PROGRAMS.items():
            if value.upper() == key or (len(value) >= 8 and uuid.startswith(value.lower())):
                return True
    return False


def no_chinese_requested(flag=False) -> bool:
    """The caller's --no-chinese, or its OC_VIEW_NO_CHINESE twin (any value but empty/0/false/no/off)."""
    return bool(flag) or (os.environ.get(NO_CHINESE_ENV) or "").strip().lower() not in ("", "0", "false", "no", "off")


def run_no_chinese(run: dict) -> bool:
    """The owner's own reading: the run record's rule, or the program's, so no receipt can drop it."""
    return bool(run.get("noChinese")) or company_facing(run.get("program"), run.get("target"))


# @beacon[
#   id=oc-view-research@research_agent_choice,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Resolves the research investigator from an explicit name, OC_VIEW_RESEARCH_AGENT or quick-grok47sub-high; an unknown name warns and uses the default, never refuses; under the no-Chinese rule a Chinese-provider choice warns and becomes a non-Chinese default.,
# ]
def research_agent_choice(value=None, *, no_chinese=False) -> str:
    """The investigator for this research call. A missing name is the env, then the built-in default.

    An unknown or non-quick name warns on stderr and uses the next default (a valid env agent, else
    Grok). This never raises: a headless boom must not stop because a flag was mistyped. Under the
    no-Chinese rule a Chinese-provider (non-allow-listed) choice warns too and becomes the env agent
    when that is non-Chinese, else Grok.
    """
    explicit = (value or "").strip() if value is not None else ""
    env = (os.environ.get(RESEARCH_AGENT_ENV) or "").strip()
    if explicit and _registered_quick(explicit):
        agent = explicit
    elif explicit:
        agent = env if _registered_quick(env) else DEFAULT_RESEARCH_AGENT
        print(f"⚠️  research agent {explicit!r} is not a registered quick agent; using {agent}", file=sys.stderr)
    elif env and _registered_quick(env):
        agent = env
    else:
        if env:
            print(f"⚠️  research agent {env!r} is not a registered quick agent; using {DEFAULT_RESEARCH_AGENT}",
                  file=sys.stderr)
        agent = DEFAULT_RESEARCH_AGENT
    if no_chinese and not non_chinese_agent(agent):
        safe = env if non_chinese_agent(env) else DEFAULT_RESEARCH_AGENT
        print(f"⚠️  research agent {agent!r} is not allowed under the no-Chinese rule; using {safe}", file=sys.stderr)
        agent = safe
    return agent


def research_launch(agent: str) -> dict:
    """Model and level from the agent file, the same pins ``start_quick`` would derive. No second table."""
    model = seat.agent_model(agent)
    variant = seat.agent_variant(agent)
    return {"agent": agent, "model": f"{model}#{variant}" if variant else model, "variant": variant}


def _grok_launch(launch: dict) -> bool:
    model = str(launch.get("model") or "")
    return model.startswith("xai/") or "grok" in str(launch.get("agent") or "")


def _start_refusal(error) -> bool:
    """A refusal visible on the start call itself: quota 429/402, a 5xx, or OpenCode unreachable."""
    if isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError)):
        return True
    return bool(_START_REFUSAL.search(str(error)))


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
    """One provenance sentence naming the investigator's actual model, or None when research did not run."""
    if not isinstance(info, dict) or not (info.get("model") or info.get("agent")):
        return None
    model, effort, agent = info.get("model"), info.get("effort"), info.get("agent")
    pinned = f"{model}:{effort}" if model and effort else (model or agent)
    who = f"{pinned} ({agent})" if agent and pinned != agent else pinned
    line = f"Investigated by {who}"
    if info.get("fallback") and info.get("requested") and info.get("requested") != agent:
        line += f"; {info['requested']} refused at start, fell back once"
    if info.get("noChinese"):
        line += "; no Chinese model (the no-Chinese rule)"
    if info.get("chineseHelpers"):
        line += "; ⚠️ yet a helper ran on a Chinese model: " + ", ".join(map(str, info["chineseHelpers"]))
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


# @beacon[
#   id=oc-view-research@leg_lines,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The gatherer brief's described list of every leg Result (the packet's legs, oc_view_story.select_sources): one line each with its handle, leg, unit, Conductor, the note lines its Result section spans and its size in the packet, marked as that leg's Result built deterministically; a socket with no Result yet or unread is named so, and on a delta a leg that changed since the base is marked.,
# ]
def leg_lines(bundle: dict) -> list[str]:
    """One line per leg of the program, in history order, for the gatherer's brief."""
    changed = {item.get("id") for item in (bundle.get("changes") or {}).get("items") or []
               if item.get("class") in ("leg", "quick_leg")}
    lines = []
    for leg in bundle.get("legs") or []:
        unit = leg.get("unit") or {}
        where = f'unit "{_crop(unit.get("title"), 90)}" {unit.get("handle")}' if unit else "directly under the program"
        who = f" · Conductor -{leg['conductor']:03d}" if isinstance(leg.get("conductor"), int) else ""
        if leg.get("status") == "result":
            first, last = (leg.get("lines") or [None, None])[:2]
            what = (f"this leg's Result, built deterministically from its socket (note lines {first}–{last} of "
                    f"{leg.get('lineCount')}), whole in the packet ({leg.get('characters') or 0:,} characters)")
            if leg.get("id") in changed:
                what += "; changed since the base, so in the changes file too"
        elif leg.get("status") == "no Result yet":
            what = "no Result section yet: its socket holds only the prompt"
        else:
            what = "its socket could not be read"
        lines.append(f'- {leg.get("handle")} · {leg.get("leg")} · {where}{who} · {what} · "{_crop(leg.get("title"), 140)}"')
    return lines


# @beacon[
#   id=oc-view-research@final_lines,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The gatherer brief's described list of the consolidators' records (the packet's consolidations, oc_view_story.select_sources), listed the way leg_lines lists the leg Results: one line each with its handle, FINAL or current PREFIX, form and state, its scope, Conductor and size in the packet, marked whole in the packet; an unread note is named so, and on a delta a record new or changed since the base is marked.,
# ]
def final_lines(bundle: dict) -> list[str]:
    """One line per FINAL (and each open scope's current PREFIX), in history order, for the gatherer's brief."""
    changed = {item.get("id") for item in (bundle.get("changes") or {}).get("items") or []
               if item.get("class") == "consolidation"}
    lines = []
    for final in bundle.get("consolidations") or []:
        scope = final.get("scope") or {}
        where = (f'scope "{_crop(scope.get("title"), 90)}" {scope.get("handle")}' if scope else
                 "the whole program" if final.get("scopeKnown", True) else "its scope as its title names it")
        who = f" · Conductor -{final['conductor']:03d}" if isinstance(final.get("conductor"), int) else ""
        kind = {"PREFIX": "current PREFIX (its scope has no FINAL yet)",
                "history summary": "current history summary (this quick program's consolidator)"}.get(final.get("kind"), "FINAL")
        how = " · ".join(str(part) for part in (final.get("form"), final.get("state")) if part)
        if final.get("read"):
            what = f"whole in the packet ({final.get('characters') or 0:,} characters)"
            if final.get("id") in changed:
                what += "; new or changed since the base, so in the changes file too"
        else:
            what = "its note could not be read"
        lines.append(f'- {final.get("handle")} · {kind}{" · " + how if how else ""} · {where}{who} · {what} · '
                     f'"{_crop(final.get("title"), 140)}"')
    return lines


# @beacon[
#   id=oc-view-research@prepare_research,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Writes one gatherer hand-off (the deterministic packet, identities inventory, current context in whole rounds; on the standing account's delta the base account and the deterministic changes file; on a follow-up the earlier questions and answers) and its select-never-answer brief, question-led for a question, in Dan's order of evidence (the consolidators' FINALs first and whole, primary and above the Conductor Reports; leg Results secondary but watched for what only they hold; then reports, decisions and the Ledger), the FINALs and the leg Results each listed as available material (final_lines, leg_lines), the rule to read every assistant message of each round it looks at, and the selection target (SELECTION_TOKENS, 450K, less only what the writer's frame leaves under the 700K ceiling); earlier boom accounts, fork Results and human-readable accounts are commentary, so it selects the records they cite; under the no-Chinese rule its helpers may only be quick-haiku55-high.,
# ]
def prepare_research(run: dict, bundle: dict, *, base: dict | None = None, packet: dict | None = None) -> dict:
    """Write this run's input files and return the gatherer's authoritative prompt.

    `bundle` is the fresh deterministic packet (everything the collector selects,
    whole), with `bundle["changes"]` on a delta; its `consolidations` (every FINAL
    and open scope's current PREFIX) and `legs` (every leg Result, select_sources)
    become the brief's described lists. `base` is the delta's base
    account entry: the standing account's own previous account (a question is
    never a delta). `run["threadFile"]` is a follow-up's earlier-questions block,
    which the writer also receives. There is exactly one output manifest path.
    `packet` (an older stored gathering) is accepted for compatibility and unused:
    the fresh deterministic packet supersedes it.
    """
    from oc_view_cache import CEILING_TOKENS, CHARS_PER_TOKEN, SELECTION_TOKENS, opus_tokens
    scratch = pack.host_path(str(run["scratch"]))
    if not scratch.is_absolute():
        raise ResearchError("Research scratch must be an absolute host-readable directory.", scratch=str(scratch))
    scratch.mkdir(parents=True, exist_ok=True)
    manifest_path = str(scratch / "research-manifest.txt")
    delta = run.get("kind") == "delta" and isinstance(base, dict) and isinstance(base.get("account"), dict)
    packet_path = _write(scratch / "deterministic-packet.txt", str(bundle.get("text") or ""))
    _write(Path(packet_path + ".provenance.json"), _json(_source_catalog(bundle)))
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
    launcher = shlex.quote(str(Path(__file__).resolve().with_name("oc.sh")))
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
        prompt.append(f"Dan's question follows up on earlier questions in a thread: {earlier_path} holds them with their "
                      "answers, verbatim, oldest first (the writer receives it too). Read it first: it says what the new "
                      "question refers to. Select for the new question read in that light; a follow-up often needs more "
                      "depth on what an earlier answer only touched.")
    finals = final_lines(bundle)
    prompt.append("Evidence, in Dan's order. FINALs first: a FINAL is a consolidator's record of a closed scope (a chain, "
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
                  + ("" if finals else " This program has no FINAL or PREFIX yet."))
    if finals:
        kinds = [final.get("kind") for final in bundle.get("consolidations") or []]
        counts = [f"{count} {name}" for count, name in (
            (kinds.count("FINAL"), "FINAL" if kinds.count("FINAL") == 1 else "FINALs"),
            (kinds.count("PREFIX"), "current PREFIX" if kinds.count("PREFIX") == 1 else "current PREFIXes"),
            (kinds.count("history summary"), "current history summary" if kinds.count("history summary") == 1
             else "current history summaries")) if count]
        prompt.append(f"The consolidators' records: {', '.join(counts)}, each in the deterministic packet whole, in history "
                      "order, under its `### consolidation` heading with its handle; `ap HANDLE` hands one over whole. "
                      "Every one:\n" + "\n".join(finals))
    prompt.append("Read every assistant message of each round you look at, not only the round's final one: an agent "
                  "often writes its answer beside a tool call and then ends the round with a one-line final message. "
                  "That holds for the current context file, a native session history and `oc.sh peek` alike; helpers "
                  "may do that reading.")
    legs = leg_lines(bundle)
    if legs:
        results = sum(leg.get("status") == "result" for leg in bundle.get("legs") or [])
        prompt.append(f"Leg Results (secondary, but watched): {results} of the program's {len(legs)} legs have a Result, "
                      "and each of those is in the deterministic packet, whole, in history order, under its `### leg` (a quick program's: "
                      "`### quick_leg`) heading with its handle. They are available material for your selection: "
                      "`render node read {\"node_handle\": \"HANDLE\", \"start_line\": FIRST, \"end_line\": LAST}` "
                      "hands over one Result alone, `ap HANDLE` its whole socket, prompt included. Every leg:\n"
                      + "\n".join(legs))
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
         f"{NO_CHINESE_FALLBACK}, never DeepSeek, GLM, Kimi, Qwen or any other Chinese-provider model, whatever the "
         "usual helper default says. " if run_no_chinese(run) else
         "Useful legwork helpers may follow the harness's current CAST rules. ")
        + "Never write target/source/code records, move archives, refresh map/cache, restart a service or open a "
        "visible browser.",
        "The hand-off is the one UTF-8 manifest file above, using existing oc_pack grammar in chronological source order: "
        "ap HANDLE for a whole note; file ABSOLUTE_PATH for saved actual material; render FAMILY VERB JSON for a read "
        "or exact line window; map/skyview/dock/estate/symbol/text/note also retain their existing meanings. One-based "
        "start_line/end_line are inclusive; offset/limit are zero-based skip/count. Whole APs must not be silent guard excerpts.",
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
    return {"prompt": "\n\n".join(prompt) + "\n", "manifestPath": manifest_path,
            "baselinePath": packet_path, "packetPath": packet_path, "inventoryPath": inventory_path,
            "currentPath": current_path, "basePath": base_path, "changesPath": changes_path,
            "delta": delta, "aimCharacters": aim_chars, "logPath": str(scratch / "gatherer.log")}


async def _notify(progress, **updates):
    if progress is not None:
        value = progress(**updates)
        if inspect.isawaitable(value):
            await value


class _SeatLog:
    """Keep library output private and observe only the actual allocation announcement."""

    def __init__(self, stream, allocated):
        self.stream, self.allocated, self.pending, self.seen = stream, allocated, "", False

    def write(self, text):
        count = self.stream.write(text)
        self.stream.flush()
        self.pending += text
        for line in self.pending.splitlines():
            match = re.match(r"^⚡ QUICK WORKER ((?:ses_|cc-)[A-Za-z0-9_-]+)\s", line)
            if match and not self.seen:
                self.seen = True
                self.allocated(match.group(1))
        if "\n" in self.pending:
            self.pending = self.pending.rsplit("\n", 1)[-1]
        return count

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _quiet_call(log_path, function, *args, allocated=None, **kwargs):
    with Path(log_path).open("a", encoding="utf-8", newline="\n") as stream:
        output = _SeatLog(stream, allocated) if allocated else stream
        with redirect_stdout(output), redirect_stderr(output):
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
    obj = metadata if isinstance(metadata, dict) else {}
    page = obj.get("pagination") if isinstance(obj.get("pagination"), dict) else obj
    if "has_more" in page or "hasMore" in page:
        return {key: page[key] for key in ("has_more", "hasMore", "next_offset", "nextOffset", "offset", "pages") if key in page}
    flags = re.findall(r'["\']?has_more["\']?\s*[:=]\s*(true|false)', text, re.I)
    if flags:
        return {"has_more": flags[-1].lower() == "true"}
    if "PAGINATION ACTIVE" in text:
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


# @beacon[
#   id=oc-view-research@render_manifest,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Renders ordered oc_pack evidence bodies with whole-note reads and per-item gaps while preserving windows archives saved-query provenance and file hashes.,
# ]
async def render_manifest(manifest: str, *, wf=None, name: str = "Boom research", coverage=None) -> dict:
    """parse_manifest → per-item render_items → compose, without a parked seat.

    Research alone continues after item SystemExit/Exception. oc_pack itself is
    unchanged and still aborts a seat-base build on an item error. File-output
    acknowledgements are gaps, never implicitly loaded files or source bodies.
    """
    try:
        parsed = pack.parse_manifest(manifest, full=True)
    except (SystemExit, Exception) as error:
        raise ResearchError(f"Research manifest could not be parsed: {error}", manifest=manifest) from error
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
                    qualifications.append("Source read is guarded/truncated; omitted lines are not covered.")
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
    text = pack.compose(name, sections, opening)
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
    merged.update(status="partial" if gaps or merged.get("status") == "partial" or merged["missing"] or
                  any(source.get("status") == "partial" for source in file_coverages) else "complete",
                  characters=len(text), bytes=len(text.encode("utf-8")), estimatedTokens=math.ceil(len(text) / 4),
                  selectedItems=sum(row["status"] != "missing" for row in items), candidateItems=len(items),
                  selectedCharacters=sum(row["characters"] for row in items), selectedBytes=sum(row["bytes"] for row in items),
                  items=[{key: value for key, value in row.items() if key not in ("calls", "file")} for row in items])
    return {"text": text, "items": items, "coverage": merged, "dependencies": dependencies, "manifest": manifest,
            "sections": [list(section) for section in sections], "name": name, "opening": opening}


def _gathering_action(run, prepared, items):
    """How the selection relates to the deterministic hand-off: whole files approved or a selection."""
    evidence = [row for row in items if row["kind"] != "text" and row["status"] != "missing"]
    whole = {prepared.get("packetPath"), prepared.get("changesPath")} - {None}
    if evidence and all(row["kind"] == "file" and row["locator"] in whole for row in evidence):
        return "approve"
    return "delta-select" if prepared.get("delta") else "select"


def _launch_gatherer(agent, *, socket, title, log_path, allocated, session_known, no_chinese=False):
    """Start the chosen seat. A Grok refusal before any session id falls back once to GLM, never to GPT;
    under the no-Chinese rule to Haiku instead, and no launch whose model is not allow-listed ever starts."""
    requested = agent
    fallback = NO_CHINESE_FALLBACK if no_chinese else GROK_START_FALLBACK

    def start(launch):
        if no_chinese and not non_chinese_model(launch["model"]):
            raise SystemExit(f"{launch['agent']} ({launch['model']}) is not allowed under the no-Chinese rule; not started")
        return _start_one(launch, socket=socket, title=title, log_path=log_path, allocated=allocated)

    launch = research_launch(agent)
    try:
        sid = start(launch)
    except (SystemExit, Exception) as error:
        if session_known() or not _grok_launch(launch) or not _start_refusal(error) or not _registered_quick(fallback):
            raise
        print(f"⚠️  {requested} refused at start ({error}); falling back once to {fallback}, not to GPT",
              file=sys.stderr)
        launch = research_launch(fallback)
        try:
            sid = start(launch)
        except (SystemExit, Exception) as fallback_error:
            raise SystemExit(f"{requested} refused at start ({error}); fallback {fallback} also failed: "
                             f"{fallback_error}") from fallback_error
        launch["fallback"] = True
    launch["requested"] = requested
    launch.setdefault("fallback", False)
    if no_chinese:
        launch["noChinese"] = True
    return sid, launch


def _start_one(launch, *, socket, title, log_path, allocated, launcher="oc_view.research", default_row="MGR_TOOL.boom"):
    """One boom seat through oc_seat.start_quick: the gatherer (its launch stamp oc_view.research · MGR_TOOL.boom), or
    the finder (oc_view_find passes oc_view.find · MGR_TOOL.finder)."""
    return _quiet_call(log_path, seat.start_quick, allocated=allocated, agent=launch["agent"], socket=socket,
                       model=launch["model"], variant=launch["variant"], program=None, parent_seat=None,
                       lookup_conductor=False, map_handles=[], title=title, launcher=launcher,
                       default_row=default_row)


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
#   comment=Starts or explicitly recollects one visible programless quick gatherer seat (default Grok 4.7; a Grok start refusal falls back once to GLM, never to GPT; under the no-Chinese rule, the run's or the program's, a Chinese choice becomes Grok, the fallback is Haiku and a helper on a Chinese model is flagged on the investigator) for a full or delta selection, then returns its rendered manifest, native usage and investigator provenance without writing an account.,
# ]
async def gather_research(run: dict, bundle: dict, *, base=None, packet=None, wf=None, progress=None) -> dict:
    """Gather selected actual bodies for oc_view_run's existing render/write tail.

    Only the gatherer child socket is captured here. Account cache, sealed
    generation, answer-AP publication and terminal readiness belong to the caller.
    A missing manifest after a stopped gatherer is a failure, never approval.
    Explicit resumeGatherer collects the same recorded seat and leaves all input
    files unchanged. A stale sessionId alone never implies a resume or a new run.
    The investigator is ``run['researchAgent']`` when the caller resolved one, else
    the flag/env/default choice. Its model and level come from the agent file.
    A Grok start that refuses before a session exists falls back once to GLM.
    The no-Chinese rule (run_no_chinese: the run record's or the program's) is
    applied here again, whoever requested the run: no Chinese model starts.
    """
    no_chinese = run_no_chinese(run)
    resuming = run.get("resumeGatherer") is True
    prepared = _existing_inputs(run) if resuming else prepare_research(run, bundle, base=base)
    recovery = {key: prepared[key] for key in ("manifestPath", "logPath", "baselinePath", "packetPath")}
    recovery.update(runId=run["runId"], result=run.get("result"), resumeGatherer=resuming,
                    sessionId=run["sessionId"] if resuming else None,
                    gathererSocket=run["gathererSocket"] if resuming else None)
    owned = None
    usage = {"gatherer": {"status": "unavailable", "sessionId": None}, "helpers": []}
    try:
        if wf is None:
            owned = common.Workflowy()
            wf = await owned.__aenter__()
        if resuming:
            socket, sid = run["gathererSocket"], run["sessionId"]
        else:
            reply = await wf.call("anchor", "point.capture", {
                "parent_handle": run.get("gathererParent") or run["result"],
                "name": "🔬 Boom research · " + str(run.get("title") or "program"),
                "content": prepared["prompt"], "ap_id": "auto"})
            captured = json.loads(reply) if isinstance(reply, str) else reply
            socket = (captured.get("detail") or {}).get("ap_id") or captured.get("ap_id")
            if captured.get("success") is False or not re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", str(socket or "")):
                raise ResearchError("Research socket capture returned no acknowledged AP-ID.", capture=captured)
            recovery["gathererSocket"] = socket
        await _notify(progress, phase="gathering", gathererSocket=socket,
                      manifestPath=prepared["manifestPath"], logPath=prepared["logPath"],
                      gathererInputs={key: value for key, value in prepared.items() if key != "prompt"})
        loop = asyncio.get_running_loop()

        def allocated(sid):
            recovery["sessionId"] = sid
            asyncio.run_coroutine_threadsafe(_notify(progress, sessionId=sid, phase="gathering"), loop).result()

        launch = None
        if not resuming:
            sid, launch = await asyncio.to_thread(
                _launch_gatherer, research_agent_choice(run.get("researchAgent"), no_chinese=no_chinese), socket=socket,
                title="Boom research · " + str(run.get("title") or "program"), log_path=prepared["logPath"],
                allocated=allocated, session_known=lambda: recovery.get("sessionId"), no_chinese=no_chinese)
            recovery["investigator"] = investigator_of(launch)
            await _notify(progress, investigator=recovery["investigator"])
        if recovery["sessionId"] != sid:
            recovery["sessionId"] = sid
            await _notify(progress, sessionId=sid, phase="gathering")
        while True:
            code = await asyncio.to_thread(_quiet_call, prepared["logPath"], seat.wait_any, sid, WAIT_SECONDS)
            if code != 2:
                break
        usage = await asyncio.to_thread(_quiet_call, prepared["logPath"], _collect_native_usage, sid)
        if launch:
            if no_chinese:  # the brief forbids it; a breach is shown on the account, never hidden
                launch["chineseHelpers"] = [helper.get("sessionId") for helper in usage.get("helpers") or []
                                            if helper.get("model") and not non_chinese_model(helper["model"])]
            recovery["investigator"] = investigator_of(launch, usage)
        if code != 0:
            raise ResearchError(f"Research gatherer could not be collected (native wait exit {code}); its known seat is retained.",
                                nativeWaitExit=code)
        manifest_file = Path(prepared["manifestPath"])
        if not manifest_file.is_file() or not manifest_file.read_text(encoding="utf-8").strip():
            raise ResearchError("Research gatherer stopped without a nonempty manifest file; no source approval was invented.")
        manifest = manifest_file.read_text(encoding="utf-8")
        await _notify(progress, phase="rendering", sessionId=sid, usage=usage,
                      investigator=recovery.get("investigator"))
        rendered = await render_manifest(manifest, wf=wf, name=str(run.get("title") or "Boom research"),
                                         coverage=bundle.get("coverage"))
        action = _gathering_action(run, prepared, rendered["items"])
        await _notify(progress, phase="rendering", gatheringAction=action)
        rendered.update(usage=usage, sessionId=sid, gathererSocket=socket,
                        gatheringAction=action, artifacts=recovery,
                        investigator=recovery.get("investigator"))
        return rendered
    except (SystemExit, Exception) as error:
        if recovery["sessionId"] and usage["gatherer"].get("sessionId") is None:
            usage = await asyncio.to_thread(_quiet_call, prepared["logPath"], _collect_native_usage, recovery["sessionId"])
        details = {**recovery, "usage": usage, **(error.details if isinstance(error, ResearchError) else {})}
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
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The ceiling guard's one trim-to-N turn: a child socket under the gatherer's socket with per-item rendered sizes, a follow-up to the same seat, then the re-rendered manifest; any failure raises so the owner drops oldest-first instead.,
# ]
async def trim_research(run: dict, bundle: dict, *, target_characters: int, wf=None, progress=None) -> dict:
    """Ask the same gatherer once to rewrite its manifest within `target_characters` of rendered evidence."""
    sid, socket, manifest = run.get("sessionId"), run.get("gathererSocket"), run.get("manifestPath")
    if not (sid and socket and manifest and wf is not None):
        raise ResearchError("The trim turn needs the gatherer's recorded seat, socket, manifest and a source connection.")
    log_path = str(pack.host_path(str(run.get("logPath") or Path(str(run["scratch"])) / "gatherer.log")))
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
        reply = await wf.call("anchor", "point.capture", {
            "parent_handle": socket, "name": "✂️ Boom trim · " + str(run.get("title") or "program"),
            "content": content, "ap_id": "auto"})
        captured = json.loads(reply) if isinstance(reply, str) else reply
        child = (captured.get("detail") or {}).get("ap_id") or captured.get("ap_id")
        if not child:
            raise ResearchError("The trim socket capture returned no AP-ID.")
        await _notify(progress, phase="gathering", trimSocket=child)
        args = SimpleNamespace(sid=sid, socket=child, model=None, variant=None, extend=False, check_only=False,
                               force=False, window=None, land_by=None, no_wait=True, timeout=WAIT_SECONDS)
        code = await asyncio.to_thread(_quiet_call, log_path, seat.cmd_resume, args)
        if code:
            raise ResearchError(f"The gatherer did not take the trim turn (resume exit {code}).")
        while True:
            code = await asyncio.to_thread(_quiet_call, log_path, seat.wait_any, sid, WAIT_SECONDS)
            if code != 2:
                break
        if code != 0:
            raise ResearchError(f"The trim turn could not be collected (native wait exit {code}).")
        text = pack.host_path(str(manifest)).read_text(encoding="utf-8")
    except ResearchError:
        raise
    except (SystemExit, Exception) as error:
        raise ResearchError(f"The trim turn failed: {error}") from error
    coverage = (bundle.get("coverage") or {}).get("deterministic", bundle.get("coverage"))
    rendered = await render_manifest(text, wf=wf, name=str(run.get("title") or "Boom research"), coverage=coverage)
    rendered["trimmed"] = True
    return rendered
