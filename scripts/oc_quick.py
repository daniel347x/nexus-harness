#!/usr/bin/env python3
r"""oc_quick.py — launch a quick or job-seeded full program in one command (⚡ QUICK PROGRAM [ap:XUWU84]).

    oc.sh quick --parent "‹session Dock›" --title-file T --job FILE --route fork|fresh|scouted --row CODE \
                --authority-file A --purpose-file P [--owed-item-file O | --owed-json-file O] \
                [--map "[ap:MAP]" ... | --no-map] [--fork-from ses_…] [--before msg_…] \
                [--worker-speed fast|standard] [--worker-thinking xhigh] [--worker quick-…] \
                [--conductor-speed fast|standard | --model provider/model] [--variant xhigh] \
                [--session NNN] [--dry-run]

For a full program, replace --route and all worker/fork flags with --full [--brief-file B].
The job stays the contract; B holds Dan's shape words for the Conductor alone. The launcher
creates the root, job and optional Brief, writes the root note and first-child card, then starts an INIT Conductor,
never a worker.
The Conductor writes the StageConfiguration from that job. --dry-run shows the records and ignition.

T holds the title, A the authority, P the purpose and O one Owed item. Each file is written first.
Each prose flag also has its direct form (--title ‹what›, --authority ‹Dan's words›, --purpose ‹for Dan›,
--owed-item ‹words›, --owed-json ‹JSON›, --queue-note ‹words›, --queue-care ‹word›, --queue-hold ‹words›): give it directly,
from a --X-file PATH, or from standard input with `-`. Use a file or a quoted heredoc for long text,
$ signs, backticks and quotes.

GPT speed has no default. At each launch and steer, choose Fast (priority tier, about 2.5 times
the subscription usage for the same work) or ordinary non-Fast Sol at the same thinking level by
the week's program load and risk of running out before the next reset. Pass the speed explicitly;
an omitted worker speed still uses the launcher's Fast fallback, not a policy choice.

Everything is checked before the first write:
  checks   --row is a codebook row (refused, with every option, when missing or unknown; `oc.sh stamp --rows`) ·
           the job file is non-empty · the route · --fork-from on the fork route · the worker's agent file · the parent,
            and every supplied Project Map resolve · the job's SkyView: line (optional; under ## Purpose, or above the
           job's first heading), when it names a handle, resolves to one node: none or a placeholder records no SkyView,
           an unknown handle or two different SkyViews are refused · Purpose/Owed pass the card limits · on the fork route the Manager session exists and the fork
           boundary is found: the first message after its latest user message (or --before), so the fork holds Dan's
           request and none of the turn in progress. --map is repeatable, accepts several values or comma lists,
           and collapses duplicate nodes. Omitted maps are inferred from repositories named in the job, using
           system.config.get's project_maps_location; missing/unreadable evidence never stops the launch. --no-map
           omits them. policy.maps records every map; policy.map keeps the first (null with no maps).
           A Claude worker (--worker quick-opus55-‹level›, quick-fable51-‹level› or quick-fable52-‹level›, medium|high|xhigh|max:
           Claude Code on Dan's Max subscription, id cc-…) is checked against the Claude host instead of OpenCode's catalog: its model and level, its composed
           prompt, a usable host and the Max quota guard and seat cap. A Claude Conductor (--model anthropic/claude-…
           --variant LEVEL: Claude Code on Max, id cc-…, bound as `execution:` in the registry) is checked the same way:
           its level, the composed Conductor prompt, the host and the quota guard.
Then, in order:
  1. the program root: a local Anchor Dock under --parent titled `⚡ QUICK PROGRAM · ‹title›`, with an AP-ID and the five
     tags of a Manager-created program root (prog-root · sift-programs--expand · sift-sessions--suppress ·
     curated--suppress · meta-meta--suppress); left unstarred;
  2. the job: `⚡ QUICK · ‹title›` under the root (AP-ID, tag prog-result), its note the job file, verbatim;
  3. fork and fresh routes: the worker starts NOW, before the Conductor, so the work begins as this command returns
     (oc_seat.start_quick_fork / start_quick). A failed start is recorded in quick_state and left to the Conductor.
     The scouted route starts no worker here: the Conductor prepares the first primary prompt, with any useful
     support, then starts it;
  4. the root note: program_interface (seed accepted, with the job's SkyView as seed.skyview when it names one, the
     field the boom's orientation frame reads; first step: prepare and run the bounded job with its useful
     support; registry row 001 reserved for oc_launch to adopt), policy (this program's StageConfiguration instance,
     profile quick; `row` the job's codebook row, which the Conductor passes to the workers it starts) and quick_state
     (running with its worker, or seeded; no support runs or history summary yet). After that write is acknowledged,
     write the Purpose card and place it first among the children (a failed card warns with the repair command and
     never blocks the Conductor launch);
  5. the Conductor: oc_launch.py --seeded, which adopts row 001, composes the quick ignition (page, root and job),
     verifies the session, ignites it and binds it. Not confirmed, it prints the one way to finish: the same launch
     again, which starts the Conductor if none was created, binds the Claude Conductor an earlier attempt created and
     ignited, and otherwise refuses and writes nothing (never a second Conductor).
--dry-run prints the plan and the root note and writes nothing.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_seat  # noqa: E402  — the quick-worker and fork-worker starters live there
import oc_backend  # noqa: E402  — which backend runs the worker (a quick-opus55 worker runs on Claude Code)
import oc_claude  # noqa: E402  — the Claude host connection (the admission of a Claude Conductor)
import oc_doorbell  # noqa: E402  — the one wake line on the Conductor it launched
import oc_managers  # noqa: E402 — the caller recorded on a job seed, never supplied by a flag
import oc_kimi_seats  # noqa: E402 — Kimi Code admission; actual starts share the seat/launch gates
import gpt62_launch_guard  # noqa: E402 — the same model ruling before a program writes anything
from oc_client import parse_model_ref  # noqa: E402
from oc_card import owed_arguments, validate_birth, write_birth  # noqa: E402
from program_cards import render_note  # noqa: E402
from oc_common import (QUICK_PAGE, Workflowy, ap_core, normalize_session_id, oc_messages,  # noqa: E402
                       primary_manager_session, map_arguments, prose_flag, resolve_sid, today)

ROOT_TAGS = ["prog-root", "sift-programs--expand", "sift-sessions--suppress", "curated--suppress", "meta-meta--suppress"]
ROUTES = ("fork", "fresh", "scouted")
SOL_MODELS = {"standard": "openai/gpt-6.1-sol", "fast": "openai/gpt-6.1-sol-fast"}
# The Conductor defaults to Claude (it reliably stays awake in a background wait); a Sol Conductor is opt-in.
DEFAULT_MODEL, DEFAULT_VARIANT, DEFAULT_WORKER = "anthropic/claude-opus-5-5", "xhigh", "quick-sol61-fast-xhigh"
SOL_CONDUCTOR_VARIANT = "xhigh"
RULE = "=" * 96


# ----------------------------------------------------------------------------- pure composition (tested)


# @beacon[
#   id=oc-quick@select_models,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Resolve independent quick-program speed and thinking flags to persisted worker agents and a Conductor model; omitted selectors use Claude Opus 5.5 xhigh and GPT-6.1 Sol Fast xhigh while explicit agents and fork inheritance stay unchanged.,
# ]
def select_models(*, worker=None, worker_speed=None, worker_thinking=None, model=None,
                  conductor_speed=None, variant=None) -> tuple[str, str, str]:
    """Resolve before I/O, retaining launcher fallbacks for omitted selectors, not choosing a speed policy.

    Named agents persist both worker dimensions for scouted starts and continuations.
    """
    if worker and (worker_speed or worker_thinking):
        raise ValueError("--worker cannot be combined with --worker-speed / --worker-thinking; choose one form")
    if model and conductor_speed:
        raise ValueError("--model cannot be combined with --conductor-speed; choose one form")
    if worker_speed is not None and worker_speed not in SOL_MODELS:
        raise ValueError("--worker-speed must be fast or standard")
    if conductor_speed is not None and conductor_speed not in SOL_MODELS:
        raise ValueError("--conductor-speed must be fast or standard")
    for level in (worker_thinking, variant):
        if level is not None and level not in oc_seat.VARIANTS:
            raise ValueError(f"unsupported thinking level: {level}")
    worker = worker or f"quick-sol61{'-fast' if (worker_speed or 'fast') == 'fast' else ''}-{worker_thinking or 'xhigh'}"
    if not re.fullmatch(r"quick-[a-zA-Z0-9-]+", worker):
        raise ValueError("--worker must name a quick-* agent, never a dispatched cast agent")
    model = model or (SOL_MODELS[conductor_speed] if conductor_speed else DEFAULT_MODEL)
    if "#" in model:
        raise ValueError("--model is provider/model without #thinking; use --variant / --conductor-thinking separately")
    parse_model_ref(model)  # rejects malformed provider/model
    default_variant = DEFAULT_VARIANT if model.startswith("anthropic/") else SOL_CONDUCTOR_VARIANT
    return worker, model, variant or default_variant


def yq(value) -> str:
    """A YAML double-quoted scalar (JSON strings are valid YAML), or null."""
    return "null" if value is None else json.dumps(str(value), ensure_ascii=False)


# @beacon[
#   id=oc-quick@root_note_text,
#   role=root_note_text,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compose the unchanged quick root or a ready job seed with its caller and optional shape Brief, one live reservation and the minimal full policy stub carrying seed_stub: true, so the birth is indexable at once. Both carry the job's optional SkyView and ordered maps; oc_launch binds row 001 and the full Conductor writes its StageConfiguration.,
# ]
def root_note_text(*, root: str, job: str, parent: str, route: str, map_handles: list[str], worker: str,
                   fork_from: str | None, before: str | None, authority: str, state: str,
                   worker_sid: str | None, record: str | None, now: str, day: str, row: str | None = None,
                   skyview: str | None = None, full: bool = False, brief: str | None = None,
                   launcher: dict | None = None) -> str:
    """The initial live-only root; the archive pointer is bound on its first close.
    program_interface and policy sit in separate fences: oc_launch edits the first
    (registry), the Conductor the second (quick_state). quick_state starts with no support runs (`support: []`) and no
    history summary (`history_summary: null`); the Conductor fills both as it supplies support. policy.maps is the full
    ordered map list; policy.map keeps its first entry (or null) for scalar-reader compatibility. policy.row (when
    given) is the job's codebook row, the --row the Conductor passes on. skyview (when given) is the job's resolved
    SkyView (resolve_skyview), written as a seeded program's is (`skyview: {handle: "[ap:…]", revision: 1}`), the one
    SkyView the boom's orientation frame reads (oc_view_story.select_sources); with none, no seed line is written.
    A full program instead starts ready with kind job, the caller and optional Brief, and only the policy stub
    the Conductor needs to write its own StageConfiguration; its job is never a worker socket or Result."""
    if full:
        who = launcher or {}
        session = who.get("conversation")
        kind = ("unknown" if not session else "fork" if who.get("fork") else
                "worker" if who.get("kind") in ("worker", "lead seat", "helper") else
                who["kind"] if who.get("kind") in ("manager", "conductor") else "session")
        return (
            f"Job-seeded program: its Conductor writes this program's StageConfiguration from the job {job} "
            "(🌱 Seed module [ap:E4T3JZ], *At a seed acceptance*); INIT [ap:QE4RXD] governs.\n\n"
            "```yaml\n"
            "program_interface:\n"
            "  schema_version: 1\n"
            f"  seeded_by: {yq(parent)}\n"
            "  seed:\n"
            "    state: ready\n"
            "    kind: job\n"
            + (f"    skyview: {{handle: {yq(skyview)}, revision: 1}}\n" if skyview else "")
            + (f"    brief: {{handle: {yq(brief)}, revision: 1}}\n" if brief else "")
            + f"    stage_configuration: {{handle: {yq(root)}, revision: 1}}\n"
            f"    launcher: {{session: {yq(session)}, kind: {kind}}}\n"
            f"    authorization: {{by: \"Dan\", record: {yq(authority)}, first_step: \"write this program's "
            "StageConfiguration from its job (Seed module, At a seed acceptance), then its first authorized step\"}\n"
            "    acceptance_record: null\n"
            "  seal: null\n"
            "  sessions:\n"
            "    - number: 1\n"
            f"      opencode_session_id: null   # reserved by oc_quick.py {day}; oc_launch binds it\n"
            "      entry_action: seeded\n"
            "      human_present: false\n"
            f"      authority: {yq(authority)}\n"
            "      state: registered\n"
            "      report: null\n"
            f"      briefs: {json.dumps([brief] if brief else [])}\n"
            "```\n\n"
            "```yaml\n"
            "policy:\n"
            f"  program: {yq(root)}\n"
            "  profile: minimal\n"
            "  seed_stub: true\n"
            "  fixtures: root-note\n"
            f"  job: {yq(job)}\n"
            f"  map: {yq(map_handles[0] if map_handles else None)}\n"
            f"  maps: {json.dumps(map_handles, ensure_ascii=False)}\n"
            f"  row: {yq(row)}\n"
            "  demand: {shape: full}\n"
            f"  authority: {yq(authority)}\n"
            "  accepted: null\n"
            "```\n"
        )
    fork = f"{{session: {yq(fork_from)}, before: {yq(before)}}}" if fork_from else "null"
    workers = f"[{yq(worker_sid)}]" if worker_sid else "[]"
    return (
        f"⚡ Quick program, run by ⚡ QUICK PROGRAM {QUICK_PAGE} (not INIT). Its job is {job}: that note is the contract, "
        f"first worker's prompt and result; the Conductor supplies useful support under {QUICK_PAGE}.\n\n"
        "```yaml\n"
        "program_interface:\n"
        "  schema_version: 1\n"
        f"  seeded_by: {yq(parent)}\n"
        "  seed:\n"
        "    state: accepted\n"
        "    kind: quick\n"
        + (f"    skyview: {{handle: {yq(skyview)}, revision: 1}}\n" if skyview else "")
        + f"    stage_configuration: {{handle: {yq(root)}, revision: 1}}\n"
        f"    authorization: {{by: \"Dan\", record: {yq(authority)}, first_step: \"prepare and run the bounded job with its useful support\"}}\n"
        "    acceptance_record: \"quick profile: accepted at launch on the authority above\"\n"
        "  seal: null\n"
        "  sessions:\n"
        "    - number: 1\n"
        f"      opencode_session_id: null   # reserved by oc_quick.py {day}; oc_launch binds it\n"
        "      entry_action: seeded\n"
        "      human_present: false\n"
        f"      authority: {yq(authority)}\n"
        "      state: registered\n"
        "      report: null\n"
        "      briefs: []\n"
        "```\n\n"
        "```yaml\n"
        "policy:\n"
        f"  profile: quick\n"
        f"  job: {yq(job)}\n"
        f"  route: {route}\n"
        f"  map: {yq(map_handles[0] if map_handles else None)}\n"
        f"  maps: {json.dumps(map_handles, ensure_ascii=False)}\n"
        f"  worker: {worker}\n"
        + (f"  row: {yq(row)}\n" if row else "")
        + f"  fork_from: {fork}\n"
        f"  authority: {yq(authority)}\n"
        "\n"
        "quick_state:\n"
        f"  state: {state}\n"
        f"  worker_sessions: {workers}\n"
        "  support: []\n"
        "  history_summary: null\n"
        "  result: null\n"
        "  question: null\n"
        f"  record: {yq(record)}\n"
        f"  updated: {yq(now)}\n"
        "```\n"
    )


def leading_json(txt: str) -> dict | None:
    """The JSON object a Workflowy reply opens with (node.edit's search/replace report puts a diff after it)."""
    try:
        obj, _ = json.JSONDecoder().raw_decode((txt or "").lstrip())
    except (json.JSONDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def as_ap(value) -> str | None:
    """An AP-ID from a Workflowy reply, bracketed: '[ap:K7M2QF]' or 'K7M2QF' → '[ap:K7M2QF]'; anything else → None."""
    s = str(value or "").strip()
    if ap_core(s):
        return f"[ap:{ap_core(s)}]"
    return f"[ap:{s}]" if re.fullmatch(r"[A-Za-z0-9]{4,12}", s) else None


def reply_ap(j: dict) -> str | None:
    return as_ap(j.get("ap_id") or (j.get("detail") or {}).get("ap_id"))


# The job template's SkyView line ([ap:XUWU84]: `SkyView: [ap:‹SKYVIEW›]` under ## Purpose). Its value opens with one
# handle: an AP-ID, a UUID or its 8-hex segment; the rest of the line is commentary. The shared landing reader and
# fence scan separate examples and the first Result or PARTIAL from the assignment. Neither is read for a declaration.
SKYVIEW_LINE = re.compile(r"^(?:\*\*|__)?SkyView[ \t]*:(?:\*\*|__)?[ \t]*(.*?)[ \t]*$", re.I)
SKYVIEW_HANDLE = re.compile(r"\[ap:[A-Za-z0-9]+\]|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![\w-])|[0-9a-f]{8}(?![\w-])",
                            re.I)
_HEADING = re.compile(r"^#{1,6}[ \t]+(.*?)[ \t#]*$")


def skyview_declarations(job_text: str) -> list[dict]:
    """The job's `SkyView:` lines where the template puts one → [{line, value, handle}] in order; handle is None when
    the value names none (the template's placeholder, `none`, other words).

    A declaration is a line opening `SkyView:` in the job's Purpose section (a heading whose first word is Purpose:
    the template's `## Purpose`) or above the job's first heading (a socket's header line); a SkyView line anywhere
    else, inside a fence, or after the first Result or PARTIAL heading is not one."""
    from oc_landing import read_landing, scan_note
    boundary = read_landing(job_text, first=True).line
    lines, _blocks, hidden = scan_note(job_text or "")
    found, section = [], "head"
    for index, line in enumerate(lines):
        if boundary is not None and index >= boundary:
            break
        if index in hidden:
            continue
        heading = _HEADING.match(line)
        if heading:
            section = "purpose" if re.match(r"purpose\b", re.sub(r"^[\W_]+", "", heading.group(1)), re.I) else "other"
            continue
        m = SKYVIEW_LINE.match(line) if section in ("head", "purpose") else None
        if m:
            handle = SKYVIEW_HANDLE.match(m.group(1).lstrip("*_` "))
            found.append({"line": index + 1, "value": m.group(1), "handle": handle.group(0) if handle else None})
    return found


# @beacon[
#   id=oc-quick@check_runtimes,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Before any write admit the Conductor on its backend (Claude, Antigravity via agy_launch_choice + Conductor prompt composition + oc_agy.connect, or OpenCode) and its quick worker through the native alias registry or existing agent admission. Native workers and Antigravity Conductors need the running host capability, never an OpenCode catalog check; Dan's GPT ruling stays on ordinary model routes.,
# ]
def check_runtimes(worker: str | None, model: str, variant: str, *, dry_run: bool = False,
                   allow_gpt62: bool = False) -> str | None:
    """Admission of the worker and the Conductor before anything is written → the worker's backend. A native alias
    uses the existing host capability; it is not an installed OpenCode agent. A Claude worker
    (quick-opus55-‹level›) is checked against the Claude host (oc_seat.validate_claude_quick); every other worker against
    OpenCode's live catalog and installed agents. An anthropic/* Conductor --model is a Claude Code Conductor on Max
    (oc_launch's Claude path; the switch OC_CLAUDE_BACKEND=opencode sends it to OpenCode, on the API, deliberately):
    validate_claude_conductor checks it; an antigravity/* Conductor --model is checked by validate_agy_conductor
    (oc_backend.agy_launch_choice + oc_agy.connect); any other Conductor model is checked against OpenCode's catalog.
    Raises SystemExit, with the host exit code on native sides. Dan's model ruling precedes catalog or host admission.
    No worker (a full program): check only the Conductor and return None."""
    native = oc_backend.native_quick_worker(worker)
    if worker and not native:
        gpt62_launch_guard.check_launch(oc_seat.agent_model(worker), agent=worker, allow_gpt62=allow_gpt62)
    gpt62_launch_guard.check_launch(f"{model}#{variant}", allow_gpt62=allow_gpt62)
    try:
        backend = oc_seat.seat_backend(worker, None) if worker else None
        if backend == "claude":
            oc_seat.validate_claude_quick(worker, dry_run=dry_run)
        elif backend == "antigravity":
            import oc_agy
            oc_agy.connect(wait=False)
        conductor_backend = oc_backend.backend_for(model)
        if conductor_backend == "claude":
            validate_claude_conductor(model, variant, dry_run=dry_run)
        elif conductor_backend == "antigravity":
            validate_agy_conductor(model, variant)
    except oc_backend.SeatError as e:
        raise SystemExit(oc_backend.report(e)) from None
    if worker and backend not in ("claude", "antigravity"):
        worker_ref = parse_model_ref(oc_seat.agent_model(worker))
        if worker_level := oc_seat.agent_variant(worker):
            worker_ref["variant"] = worker_level
        oc_seat.validate_quick_runtime(worker_ref, agent=worker, dry_run=dry_run)
    if conductor_backend not in ("claude", "antigravity"):
        oc_seat.validate_quick_runtime(parse_model_ref(f"{model}#{variant}"))
    return backend


def validate_agy_conductor(model: str, variant: str | None) -> dict:
    """Admission of an Antigravity Conductor before a quick program writes anything: validate model and level through
    oc_backend.agy_launch_choice, verify the Antigravity Conductor prompt composes, and probe the local host through
    oc_agy.connect(wait=False). Never falls back to OpenCode's catalog."""
    import oc_agy
    from claude_headless.seat_prompt import compose_agy_conductor_prompt
    choice = oc_backend.agy_launch_choice(model, variant)
    try:
        compose_agy_conductor_prompt()   # its warnings print once, at oc_launch
    except ValueError as e:
        raise oc_backend.SeatError(f"❌ {e}") from None
    oc_agy.connect(wait=False)
    return choice


def validate_claude_conductor(model: str, variant: str, *, dry_run: bool = False) -> dict:
    """Admission of a Claude Code Conductor before a quick program writes anything: its model and level, the composed
    Conductor prompt (doctrine drift warns loudly, never refuses), a usable host and the Max quota guard (oc_launch
    repeats every check before it reserves the row). A dry run prints what a real launch would refuse. → the launch
    choice."""
    from claude_headless.seat_prompt import compose_conductor_prompt
    choice = oc_backend.claude_launch_choice(model=model, variant=variant)
    try:
        compose_conductor_prompt()   # its warnings print once, at oc_launch
    except ValueError as e:
        raise oc_backend.SeatError(f"❌ {e}") from None
    try:
        oc_backend.quota_guard(oc_claude.connect(), role="conductor")
    except oc_backend.SeatError as e:
        if not dry_run:
            raise
        print(f"⚠️  pending: a real launch would refuse the Claude Conductor now: {e}", flush=True)
    return choice


def launch_output(out: str) -> tuple[str, str | None]:
    """oc_launch's output as shown, and the inbox agent's watch line: its own wake line (or, while the inbox agent
    covers, the line saying the inbox's bell watches this program: oc_launch.inbox_watch) is left out here, because
    the summary prints it once, last."""
    watched = next((line for line in out.splitlines() if line.startswith("📥 ") and " watches " in line), None)
    shown = "\n".join(line for line in out.rstrip().splitlines() if not line.startswith("🛎️") and line != watched)
    return shown, watched


def launch_result(stdout: str) -> tuple[str | None, str | None, str, dict | None]:
    """Decode oc_launch --json stdout via the shared receipt reader -> (confirmed_sid, created_sid, display_stdout, receipt).

    Confirmation requires session, bound=True and ignited=True on the owner's receipt; an unconfirmed created/adopted
    Conductor is reported separately from session + allocation. The child receipt line is stripped from display_stdout."""
    import oc_receipt
    display, receipt = oc_receipt.split_receipt(stdout or "")
    if not isinstance(receipt, dict):
        return None, None, display, None
    session = receipt.get("session")
    if not isinstance(session, str) or not session:
        return None, None, display, receipt
    if receipt.get("bound") is True and receipt.get("ignited") is True:
        return session, None, display, receipt
    if receipt.get("allocation") in ("created", "adopted"):
        return None, session, display, receipt
    return None, None, display, receipt


def relaunch_command(root: str, model: str, variant: str, authority: str, title: str,
                     *, allow_gpt62: bool = False, full: bool = False, brief: str | None = None) -> str:
    """The one relaunch for an unconfirmed Conductor, retaining a full program's shape Brief and INIT route."""
    from published_source import stable_entry
    return shlex.join(["bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "launch", root, "--seeded"] +
                      ([] if full else ["--quick"]) +
                      ["--model", model, "--variant", variant, "--authority", authority,
                       "--name", title if full else f"⚡ {title}"] +
                      (["--brief", brief] if brief else []) +
                       (["--allow-gpt62"] if allow_gpt62 else []))


# ----------------------------------------------------------------------------- Workflowy


async def wf_call(wf: Workflowy, family: str, verb: str, params: dict) -> dict:
    """One Workflowy call → its JSON reply; a refusal stops the command loudly."""
    txt = await wf.call(family, verb, params)
    j = leading_json(txt)
    if j is None:
        raise SystemExit(f"❌ {family}.{verb}: unexpected reply: {txt[:300]}")
    if j.get("success") is False:
        raise SystemExit(f"❌ {family}.{verb} failed: {json.dumps(j.get('error'), ensure_ascii=False)[:500]}")
    return j


async def resolve(wf: Workflowy, handle: str, what: str) -> dict:
    j = await wf_call(wf, "node", "resolve", {"node_handle": handle})
    if not j.get("match_count") or not j.get("uuid"):
        raise SystemExit(f"❌ {what} {handle} does not resolve ({j.get('hint') or 'no node'}): nothing written")
    return j


# @beacon[
#   id=oc-quick@resolve_skyview,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The job's optional SkyView line (template ## Purpose, or above the first heading; never a fenced example or the report body) resolved before any write into the one handle root_note_text seeds as seed.skyview, the boom frame's SkyView: no line is silent, a value naming no handle records none with one line, an unknown handle or two different SkyViews refuse with nothing written, repeats collapse by node.,
# ]
async def resolve_skyview(wf: Workflowy, job_text: str) -> str | None:
    """The job's one SkyView before any write → its AP-ID (else its UUID), or None when the job names none.

    The declarations are skyview_declarations'. No SkyView line: None, silently (the launch is as before). Lines that
    name no handle (the template's placeholder, `none`): None, with one line saying so. Every named handle resolves
    as --map's do (one that does not refuses: nothing written); handles naming one node collapse, two different
    nodes refuse (the boom's frame reads one SkyView). A line naming a handle outranks one naming none."""
    declared = skyview_declarations(job_text)
    named = [d for d in declared if d["handle"]]
    if not named:
        if declared:
            value = declared[0]["value"]
            print(f"🧭 no SkyView recorded: the job's SkyView: line (line {declared[0]['line']}) names no handle "
                  f"({value[:80] + ('…' if len(value) > 80 else '') if value else 'empty'})", flush=True)
        return None
    found: dict[str, tuple[str, str]] = {}
    for d in named:
        j = await resolve(wf, d["handle"], f"the job's SkyView (line {d['line']}):")
        if j["uuid"] not in found:
            ap = str(j.get("ap_id") or "")
            found[j["uuid"]] = (ap if ap_core(ap) else j["uuid"], str(j.get("name") or ""))
    if len(found) > 1:
        raise SystemExit(f"❌ the job names {len(found)} different SkyViews ({', '.join(h for h, _ in found.values())}); "
                         "keep one SkyView: line (the boom's frame reads one): nothing written")
    handle, name = next(iter(found.values()))
    print(f"🧭 SkyView {handle} recorded in the seed: {name[:100] + ('…' if len(name) > 100 else '')}", flush=True)
    return handle


async def check(a, job_text: str) -> dict:
    """Before writes: resolve supplied handles and the job's SkyView, or infer maps from the job unless --no-map;
    keep map order and AP-IDs."""
    async with Workflowy() as wf:
        parent = await resolve(wf, a.parent, "--parent")
        maps, seen = [], set()
        for handle in map_arguments(a.map):
            mp = await resolve(wf, handle, "--map")
            if mp["uuid"] not in seen:
                ap = str(mp.get("ap_id") or "")
                maps.append(ap if ap_core(ap) else mp["uuid"])
                seen.add(mp["uuid"])
        skyview = await resolve_skyview(wf, job_text)
        if not a.map and not a.no_map:
            maps = await oc_seat.infer_maps(job_text, wf=wf)
    return {"parent": parent, "maps": maps, "skyview": skyview}


# @beacon[
#   id=oc-quick@create_home,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Create a program-kind quick or full root without an automatic star, then capture the verbatim job as socket or spec and the optional shape Brief as brief. Return root and job handles, with the Brief handle on the launch namespace for row 001 and its ignition; the birth card follows the acknowledged canonical root note in write_root. Stars and Keep remain Dan's choices.,
# ]
async def create_home(a, job_text: str) -> tuple[str, str, str]:
    """Create an unstarred root, job and optional full Brief → (root AP-ID, root uuid, job AP-ID).
    Pass each record's kind; keep the optional shape Brief's handle as a.brief_handle for launch."""
    full = getattr(a, "full", False)
    async with Workflowy() as wf:
        j = await wf_call(wf, "anchor", "dock.create", {"name": f"{'PROGRAM' if full else '⚡ QUICK PROGRAM'} · {a.title}", "parent_handle": a.parent,
                                                         "local": True, "extra_tags": ROOT_TAGS, "record_kind": "program"})
        root_uuid = ((j.get("detail") or {}).get("root_node_ids") or [None])[0]
        if not root_uuid:
            raise SystemExit(f"❌ dock.create returned no node id: {json.dumps(j)[:300]}")
        j = await wf_call(wf, "anchor", "point.assign_id", {"node_handle": root_uuid, "ap_id": "auto",
                                                         "record_kind": "program"})
        root = reply_ap(j)
        if not root:
            raise SystemExit(f"❌ assigning the root's AP-ID returned none (root {root_uuid}): {json.dumps(j)[:300]}")
        j = await wf_call(wf, "anchor", "point.capture", {"parent_handle": root_uuid,
                      "name": f"{'📋 Job' if full else '⚡ QUICK'} · {a.title}", "content": job_text, "ap_id": "auto",
                      "tags": ["prog-spec--expand"] if full else ["prog-result"],
                      "record_kind": "spec" if full else "socket"})
        job = reply_ap(j)
        if not job:
            raise SystemExit(f"❌ capturing the job returned no AP-ID (root {root}): {json.dumps(j)[:300]}")
        if full and a.brief_text is not None:
            j = await wf_call(wf, "anchor", "point.capture", {"parent_handle": root_uuid,
                      "name": f"📨 Brief · {a.title} · shape · for -001 · rev 1", "content": a.brief_text,
                      "ap_id": "auto", "tags": ["prog-brief--expand"], "record_kind": "brief"})
            a.brief_handle = reply_ap(j)
            if not a.brief_handle:
                raise SystemExit(f"❌ capturing the Brief returned no AP-ID (root {root}): {json.dumps(j)[:300]}")
    return root, root_uuid, job


# @beacon[
#   id=oc-quick@write_root,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Acknowledge the canonical root note before calling the ordinary birth-card writer on the same client; ProgramCards retains its identity validator and first-child placement. A card failure keeps the root and job and reports the existing repair command without blocking the Conductor.,
# ]
async def write_root(root: str, note: str, *, purpose: str, owed=None, by: str = 'launcher', full: bool = False):
    """Write the canonical identity, then its first-child card; never publish a birth card against an empty root.

    The ordinary best-effort card writer owns card failures and repair messages. A failed root write reaches no card.
    This launcher writes no Board row for either kind of program.
    """
    async with Workflowy() as wf:
        await wf_call(wf, "node", "edit", {"node_handle": root, "note": note, "return_diff": False})
        await write_birth(wf, root, purpose=purpose, owed=owed, by=by, kind='full' if full else 'quick')


def _birth_sensitivity(parent: str | None) -> str:
    """company_restricted when the no-Chinese rule is requested or the parent handle reads company-facing; else standard."""
    try:
        import oc_view_research
        if oc_view_research.no_chinese_requested():
            return "company_restricted"
        if parent:
            try:
                if oc_view_research.company_facing(parent, strict_program=False):
                    return "company_restricted"
            except oc_view_research.SensitivityUnreadableError:
                return "company_restricted"     # fail closed: an unreadable parent keeps the restriction
    except Exception:  # noqa: BLE001 — an unreadable decision seeds standard; every reader stays fail-closed
        return "standard"
    return "standard"


# @beacon[
#   id=oc-quick@seed_program_birth,
#   slice_labels=opc-program-core,opc-room-api,
#   kind=ast,
#   comment=W6-Engine-Typed synchronous birth seed: writes the new root's durable meta_program_truth (kind, root_id, job/SkyView/Brief/Project Map pointers, sensitivity_class) and, once the root note exists, its typed policy authority prog_records(kind='program_config') resolved by policy.resolve_policy_docs — BEFORE any seat starts, so company_facing(root) and Room.policy are authoritative from birth; an unreadable engine is one warning on stderr, never a failed launch.,
# ]
def seed_program_birth(program: str, *, kind: str | None = None, root_note: str | None = None,
                       job_ap: str | None = None, skyview_ap: str | None = None, brief_ap: str | None = None,
                       project_map_ap: str | None = None,
                       sensitivity_class: str | None = None, root_id: str | None = None) -> None:
    """Seed this root's typed birth now (durable truth, and its policy once the note exists); never a Workflowy write."""
    try:
        from engine.meta import Meta, policy as meta_policy
        from engine.prog import ProgRecords
        from engine.store import Store
        store = Store.open()
        try:
            ProgRecords.ensure(store)
            if kind is not None and root_note is not None:
                resolved = meta_policy.resolve_policy_docs(program_handle=program, root_note=root_note,
                                                           kind_hint=kind)
                if resolved.get("policy_coverage") == "ok" and isinstance(resolved.get("policy"), dict):
                    ProgRecords(store).set_program_config(
                        program, kind=resolved.get("kind") or kind,
                        stage_config_handle=resolved.get("stage_config_handle"),
                        policy_source=resolved.get("policy_source") or "quick_policy",
                        policy=resolved["policy"],
                        superseded_root_policy=int(bool(resolved.get("superseded_root_policy"))))
            fields = {key: value for key, value in (("kind", kind), ("sensitivity_class", sensitivity_class),
                                                    ("job_ap", job_ap), ("skyview_ap", skyview_ap),
                                                    ("brief_ap", brief_ap),
                                                    ("project_map_ap", project_map_ap),
                                                    ("root_id", root_id)) if value is not None}
            Meta(store).set_program_meta(program, **fields)
        finally:
            store.close()
    except Exception as error:  # noqa: BLE001 — the root is already written; the keeper will index it too
        print(f"⚠️ {program}: the typed program birth was not seeded "
              f"({' '.join(str(error).split())[:160]})", file=sys.stderr)


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=oc-quick@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Launch quick routes including native quick worker aliases, or a job-seeded full program with no worker, without starring new programs. Reuse Purpose runtime queue and SkyView checks, skip irrelevant file-based Kimi checks for native aliases, consume oc_launch's --json receipt rather than parsing printed sid/CREATED lines, print a concise launch receipt without echoing authority prose, bars or child oc_launch chatter on success, carry the same Contract C receipt and root fact through under --json, and write the canonical root note before its first-child card while preserving the final wake line.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Launch one quick or job-seeded full program, including a registered native quick worker.
    Keep its Purpose card, never an automatic program star or a Board row.

    Help distinguishes explicit GPT speed choices from the existing launcher fallbacks.
    Explicit Kimi choices remain allowed when their shared open-seat admission has room.
    Dan's model ruling is checked before writes; an explicit replay override reaches both actual starters.
    Only explicit queue flags create this quick program's overlay entry, before its worker starts.
    Full programs start no worker and pass their optional shape Brief to the existing seeded INIT ignition.
    A Conductor caller must still hold its own program before the first write; every other caller is unchanged.
    """
    ap = argparse.ArgumentParser(
        usage="oc.sh quick --parent AP --title-file F --job FILE (--route R | --full) --row CODE --authority-file F --purpose-file F [options]",
        description="Launch a quick or job-seeded full program (--full) in one command.",
        epilog="Docs: docs/REFERENCE.md (Quick-run model selection; The allocator overlay).",
    )
    ap.add_argument("--parent", metavar="AP", required=True, help="Manager session Dock for program root")
    prose_flag(ap, "--title", metavar="TEXT", required=True, help="short job title")
    ap.add_argument("--job", metavar="FILE", required=True, help="job file copied verbatim as job note")
    ap.add_argument("--full", action="store_true",
                    help="job-seeded full program (Conductor writes config)")
    ap.add_argument("--brief-file", metavar="F", help="--full only: Dan's shape Brief (UTF-8 file or -)")
    ap.add_argument("--route", metavar="R", choices=ROUTES, help="worker route: fork | fresh | scouted")
    prose_flag(ap, "--authority", metavar="TEXT", required=True, help="Dan's launch authority words")
    prose_flag(ap, "--purpose", metavar="TEXT", required=True, help="Purpose card text for Dan")
    from engine.prog.cards import OWED_ACTION_KINDS, OWED_URGENCIES
    prose_flag(ap, "--owed", metavar="none", action="append",
               help="only 'none' now (clears Owed); write items with --owed-item or --owed-json")
    prose_flag(ap, "--owed-item", metavar="TEXT", action="append",
               help="repeatable typed Owed item text; owners, kind and urgency come from --owed-* below")
    prose_flag(ap, "--owed-json", metavar="JSON",
               help="structured Owed input: JSON item object or array with text/owners/action_kind/state/urgency")
    ap.add_argument("--owed-owners", metavar="dan,manager", default="dan",
                    help="comma-separated owners for --owed-item / --owed-json without owners (default: dan)")
    ap.add_argument("--owed-kind", choices=OWED_ACTION_KINDS, default="action",
                    help="action kind for new Owed items (default: action)")
    ap.add_argument("--owed-urgency", choices=OWED_URGENCIES, default="batch",
                    help="urgency for new Owed items (default: batch)")
    maps = ap.add_mutually_exclusive_group()
    maps.add_argument("--map", action="extend", nargs="+", metavar="AP",
                      help="Project Map(s), repeatable/comma (else infer)")
    maps.add_argument("--no-map", action="store_true", help="record no Project Maps; skip inference")
    ap.add_argument("--fork-from", metavar="SID", help="fork route: Manager session id")
    ap.add_argument("--before", metavar="MSG", help="fork route: message id to fork before")
    ap.add_argument("--worker", metavar="AGENT",
                    help=f"quick-* worker (fallback {DEFAULT_WORKER})")
    ap.add_argument("--worker-speed", metavar="S", choices=tuple(SOL_MODELS),
                    help="explicit speed: fast|standard (fallback fast)")
    ap.add_argument("--worker-thinking", metavar="L", choices=oc_seat.VARIANTS,
                    help="worker thinking: low..max (default xhigh)")
    ap.add_argument("--row", metavar="CODE", help="REQUIRED codebook row (oc.sh stamp --rows)")
    conductor = ap.add_mutually_exclusive_group()
    conductor.add_argument("--model", help=f"Conductor model (default {DEFAULT_MODEL})")
    conductor.add_argument("--conductor-speed", metavar="S", choices=tuple(SOL_MODELS),
                           help="Sol Conductor speed: fast|standard (not Claude)")
    thinking = ap.add_mutually_exclusive_group()
    thinking.add_argument("--variant", metavar="LVL", choices=oc_seat.VARIANTS,
                          help=f"Conductor thinking: low..max (default {DEFAULT_VARIANT})")
    thinking.add_argument("--conductor-thinking", metavar="L", dest="variant", choices=oc_seat.VARIANTS,
                          help="alias for --variant")
    ap.add_argument("--continuations", metavar="N", help="legacy no-op (no worker-start cap)")
    ap.add_argument("--board", metavar="X", help="legacy no-op (no Board rows)")
    ap.add_argument("--session", metavar="NNN", help="Manager stamp (default .oc_config.json)")
    ap.add_argument("--dry-run", action="store_true", help="validate and print plan/root note; no writes")
    ap.add_argument("--allow-gpt62", action="store_true",
                    help="replay override: allow GPT-6.2 (OC_ALLOW_GPT62=1)")
    ap.add_argument("--json", action="store_true", help="emit compact Contract C JSON receipt on last line")
    from oc_allocator_queue import queue_flags
    queue_flags(ap)
    for act in ap._actions:
        flag = act.option_strings[0] if act.option_strings else ""
        if flag.endswith("-file") and act.help and "quoted heredoc" in act.help:
            if len(flag) > 15:
                act.metavar = "F"
            act.help = f"UTF-8 file or - (stdin) for {flag[:-5]}"
        elif flag.startswith("--queue-"):
            field = flag.removeprefix("--queue-")
            act.metavar = "CLS" if field == "class" else "TEXT"
            act.help = f"optional allocator {field}"
    a = ap.parse_args(argv)
    want_json = bool(a.json)
    rec: dict = {"agent": "conductor"}
    from engine.prog.cards import CardsNotMigrated
    try:
        rc = _run_quick(ap, a, rec)
    except CardsNotMigrated as error:
        print(f"❌ {error}", file=sys.stderr, flush=True)
        if want_json:
            import oc_receipt
            oc_receipt.emit_receipt("failed", error=oc_receipt.make_error("cards_migration_pending", str(error)), **rec)
        return 75
    except SystemExit as exc:
        if not want_json:
            raise
        import oc_receipt
        code = exc.code
        if isinstance(code, str):
            print(code, file=sys.stderr, flush=True)
            rc, msg = 1, code
        elif isinstance(code, int):
            rc, msg = code, "" if code == 0 else f"exit {code}"
        else:
            rc, msg = (0, "") if code is None else (1, str(code))
        outcome = rec.pop("outcome", None) or ("ok" if rc == 0 else "failed")
        err = rec.pop("error", None)
        if rc != 0 and err is None:
            err = oc_receipt.make_error("operation_failed", msg)
        oc_receipt.emit_receipt(outcome, error=err, **rec)
        return rc
    if want_json:
        import oc_receipt
        outcome = rec.pop("outcome", None) or ("ok" if rc == 0 else "failed")
        err = rec.pop("error", None)
        if rc != 0 and err is None:
            err = oc_receipt.make_error("operation_failed", f"exit {rc}")
        oc_receipt.emit_receipt(outcome, error=err, **rec)
    return rc


# @beacon[
#   id=oc-quick@conductor_launch_fence,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=Use the shared CLI fence before quick-program creation: a known Conductor must hold its own bound program, never the new root. One Room identity read establishes eligibility; unknown identity leaves other callers usable and unknown authority for an identified Conductor refuses.,
# ]
def conductor_launch_fence() -> None:
    """Refuse a retired Conductor before `oc.sh quick` writes anything; every other caller returns at once."""
    from conductor_fence import require_conductor_hold
    require_conductor_hold()


# @beacon[
#   id=oc-quick@_run_quick,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Validate the launch before writes (translating structured --owed-item/--owed-json/--owed none via oc_card.owed_arguments with zero prose owner parsing), create the root and job, start a fresh or fork worker when requested, then acknowledge the canonical root note and seed its policy row at birth before writing the first-child card and launching the Conductor. A Conductor caller must still hold its own program before the first write. Full launches start no worker; dry runs write nothing and all routes retain the structured launch receipt.,
# ]
def _run_quick(ap: argparse.ArgumentParser, a: argparse.Namespace, rec: dict) -> int:

    # ---- local checks
    if a.full:
        for flag in ("route", "fork_from", "before", "worker", "worker_speed", "worker_thinking"):
            if getattr(a, flag) is not None:
                ap.error(f"--{flag.replace('_', '-')} is not allowed with --full")
    else:
        if a.brief_file is not None:
            ap.error("--brief-file is allowed only with --full")
        if a.route is None:
            ap.error("--route is required without --full")
    if a.job == "-" and a.brief_file == "-":
        ap.error("--job - and --brief-file - cannot share stdin")
    a.row = oc_seat.checked_row(a.row, required=True, where="`oc.sh quick`, the quick program's worker",
                                nothing="Nothing written.")
    try:
        birth_owed, _ = owed_arguments(argparse.Namespace(
            owed=a.owed, owed_item=a.owed_item, owed_json=a.owed_json,
            owed_owners=a.owed_owners, owed_kind=a.owed_kind, owed_urgency=a.owed_urgency,
            owed_close=None,
        ))
        card_plan = validate_birth(a.purpose, birth_owed)
        a.worker, a.model, a.variant = select_models(worker=a.worker, worker_speed=a.worker_speed,
                worker_thinking=a.worker_thinking, model=a.model, conductor_speed=a.conductor_speed, variant=a.variant)
        if a.full:
            a.worker = None
    except ValueError as e:
        ap.error(str(e))
    from oc_common import read_text_source
    try:
        job_text = read_text_source(a.job, **({"strip": False} if a.full else {}))
    except (OSError, UnicodeError, SystemExit) as error:
        raise SystemExit(f"❌ --job {a.job}: {error}") from None
    a.brief_text, a.brief_handle = None, None
    if a.brief_file is not None:
        try:
            a.brief_text = read_text_source(a.brief_file, strip=False)
        except (OSError, UnicodeError, SystemExit) as error:
            raise SystemExit(f"❌ --brief-file {a.brief_file}: {error}: nothing written") from None
    if a.route == "fork" and not a.fork_from:
        raise SystemExit("❌ the fork route needs --fork-from ‹your session id› (the first line of context_status)")
    if a.route != "fork" and (a.fork_from or a.before):
        raise SystemExit(f"❌ --fork-from / --before belong to the fork route, not '{a.route}'")
    if a.continuations is not None:
        print(f"ℹ️  --continuations {a.continuations} ignored: quick programs have no worker-start cap", flush=True)
    if a.session:
        try:
            a.session = normalize_session_id(a.session)
        except ValueError as e:
            raise SystemExit(str(e))
        oc_seat._SESSION_OVERRIDE = a.session
    session = a.session or primary_manager_session() or "?"
    a.card_by = f'Manager-Session-{session}'
    for part in card_plan.values():
        if part:
            part['by'] = a.card_by

    # ---- the fork boundary
    fork_from, before = None, None
    if a.route == "fork":
        oc_seat.refuse_claude_fork(a.fork_from)
        fork_from = resolve_sid(a.fork_from)
        msgs = oc_messages(fork_from)
        if a.before:
            if a.before not in {m.get("id") for m in msgs}:
                raise SystemExit(f"❌ --before {a.before} is not a message of {fork_from}: nothing written")
            before = a.before
        else:
            try:
                before = oc_seat.fork_boundary(msgs)
            except ValueError as e:
                raise SystemExit(f"❌ {fork_from}: {e}: nothing written")
            if not before:
                raise SystemExit(f"❌ nothing follows the latest user message of {fork_from}, so the fork has no stable "
                                 "boundary: run this from inside the Manager's turn, or pass --before msg_…")
        source = oc_seat.session_of(fork_from)
        gpt62_launch_guard.check_launch((source or {}).get("model"), agent=(source or {}).get("agent"),
                                       allow_gpt62=a.allow_gpt62)

    # ---- Workflowy checks
    found = asyncio.run(check(a, job_text))
    parent = found["parent"]["uuid"]
    map_handles = found["maps"]
    skyview = found.get("skyview")

    check_runtimes(a.worker, a.model, a.variant, dry_run=a.dry_run,
                   **({"allow_gpt62": True} if a.allow_gpt62 else {}))

    # Read the existing seats once for the whole plan, not once per requested
    # model. These are not reservations: each actual starter rechecks under the
    # shared count/create/send lock, so another launch cannot race this preview.
    choices = [(a.model, None, a.variant)]
    if a.route == "fresh":
        native = oc_backend.native_quick_worker(a.worker)
        if not native:
            choices.append((oc_seat.agent_model(a.worker), a.worker, oc_seat.agent_variant(a.worker)))
    # A fork uses its native source model, not a.worker (only a later fresh
    # fallback). start_quick_fork gates that exact inherited model itself.
    # Scouted workers do not start here; their eventual start has its own gate.
    kimi = [choice for choice in choices if oc_kimi_seats.is_kimi(choice[0])]
    if kimi:
        model, agent, level = kimi[-1]
        oc_kimi_seats.require_room(model, agent=agent, variant=level, dry_run=a.dry_run)

    launcher = oc_managers.caller_identity() if a.full else None
    day, now = today(), datetime.now().strftime("%Y-%m-%d %H:%M")
    from oc_seat_posture import model_of_agent, posture_lines
    seats = [("conductor", "Conductor", f"{a.model}#{a.variant}")]
    if not a.full and a.route != "fork":
        seats.append(("implementers", "worker", model_of_agent(a.worker)))
    actionable_posture = [line for line in posture_lines(seats, flag="--worker")
                          if line.lstrip().startswith(("⚠️", "❌", "🔴"))]
    if a.dry_run:
        print(f"DRY RUN · {'FULL' if a.full else 'QUICK'} PROGRAM · {a.title}")
        if a.full:
            print(f"  row {a.row} · maps {', '.join(map_handles) or 'null'} · no worker starts at launch")
        else:
            print(f"  route {a.route} · worker {a.worker if a.route != 'fork' else f'fork of {fork_from} before {before}'} · "
                  f"row {a.row} · maps {', '.join(map_handles) or 'null'}")
        if a.route == "fork":
            print(f"  fork inherits the Manager's model/thinking; fresh fallback only: {a.worker}")
        print(f"  Conductor {a.model}#{a.variant} · parent {parent} · Manager-Session-{session}")
        for line in actionable_posture:
            print(f"  {line}", flush=True)
        print(f"📇 Card · {a.title} ({len(render_note(card_plan).encode('utf-8'))} B)")
        print(root_note_text(root="[ap:‹ROOT›]", job="[ap:‹JOB›]", parent=parent, route=a.route, map_handles=map_handles,
                             worker=a.worker, fork_from=fork_from, before=before, authority=a.authority, state="running" if a.route != "scouted" else "seeded",
                             worker_sid="ses_‹worker›" if a.route != "scouted" else None, record=None, now=now, day=day,
                             row=a.row, skyview=skyview,
                             **({"full": True, "brief": "[ap:‹BRIEF›]" if a.brief_text is not None else None,
                                 "launcher": launcher} if a.full else {})))
        if a.full:
            print(f"📋 Job · {a.title} ({len(job_text.encode('utf-8'))} B)")
            if a.brief_text is not None:
                print(f"📨 Brief · {a.title} · shape · for -001 · rev 1 ({len(a.brief_text.encode('utf-8'))} B)")
            from oc_launch import compose_ignition
            print("  ignition: " + compose_ignition("[ap:‹ROOT›]", False, 1, False,
                  ["[ap:‹BRIEF›]"] if a.brief_text is not None else [], a.model, a.variant))
            print("Board row: the Manager adds it (a full program)")
        print("DRY RUN — nothing written, no session created.")
        rec["outcome"] = "dry_run"
        return 0
    for line in actionable_posture:
        print(line, flush=True)

    conductor_launch_fence()   # a retired Conductor writes nothing below this line

    # ---- 1–2. the home and the job
    root, root_uuid, job = asyncio.run(create_home(a, job_text))
    rec["root"] = root
    if any(getattr(a, f"queue_{field}") is not None for field in ("class", "care", "note", "hold")):
        from oc_allocator_queue import event
        asyncio.run(event(root, a, words=a.title))

    # ---- 3a. the typed birth truth, BEFORE any seat starts (company_facing(root) is authoritative from here)
    seed_program_birth(root, kind="full" if a.full else "quick", job_ap=job, skyview_ap=skyview,
                       brief_ap=a.brief_handle, project_map_ap=(map_handles[0] if map_handles else None),
                       sensitivity_class=_birth_sensitivity(a.parent), root_id=root_uuid)

    # ---- 3. the worker, before the Conductor (fork and fresh)
    worker_sid, record, state, worker_limit = None, None, "seeded", False
    if a.route in ("fork", "fresh"):
        try:
            # Started before its Conductor, so no lookup: that Conductor will be registry row 001 (conductor_n=1).
            if a.route == "fork":
                worker_sid = oc_seat.start_quick_fork(source=fork_from, before=before, socket=job, program=root,
                                                      title=a.title, map_handles=map_handles, lookup_conductor=False,
                                                      conductor_n=1, launcher="oc_quick", row=a.row,
                                                      **({"allow_gpt62": True} if a.allow_gpt62 else {}))
            else:
                worker_sid = oc_seat.start_quick(agent=a.worker, socket=job, program=root, title=a.title,
                                                 lookup_conductor=False, conductor_n=1, map_handles=map_handles,
                                                  launcher="oc_quick", row=a.row,
                                                  **({"allow_gpt62": True} if a.allow_gpt62 else {}))
            state = "running"
        except oc_kimi_seats.SeatLimit:
            worker_limit = True
            record = "Kimi Code worker refused at the open-seat limit; use the same-level Sol fallback"
        except (SystemExit, oc_backend.SeatError) as e:
            record = f"worker start failed at launch: {str(e)[:300]}"
            print(f"⚠️  {record}: the Conductor will start it (state seeded)")

    # ---- 4. the canonical root note, then the card (no Board row)
    note = root_note_text(root=root, job=job, parent=parent, route=a.route, map_handles=map_handles, worker=a.worker,
                          fork_from=fork_from, before=before, authority=a.authority,
                          state=state, worker_sid=worker_sid, record=record, now=now, day=day, row=a.row,
                          skyview=skyview,
                          **({"full": True, "brief": a.brief_handle, "launcher": launcher} if a.full else {}))
    asyncio.run(write_root(root, note, purpose=a.purpose, owed=birth_owed, by=a.card_by, full=a.full))
    # The keeper's first pass is seconds away; the new root's policy is answerable from this moment on.
    seed_program_birth(root, kind="full" if a.full else "quick", root_note=note, root_id=root_uuid)
    if worker_limit:
        import oc_receipt
        rec.update(outcome="failed", bound=False, ignited=False,
                   error=oc_receipt.make_error("operation_failed", record or "Kimi Code worker refused"))
        print(f"QUICK PROGRAM SEEDED · {root} · {job}: Kimi worker refused; no Conductor started.")
        return oc_kimi_seats.LIMIT_EXIT

    # ---- 5. the Conductor
    cmd = [sys.executable, "-X", "utf8", str(Path(__file__).resolve().parent / "oc_launch.py"), root, "--seeded"] + (
           [] if a.full else ["--quick"]) + ["--model", a.model, "--variant", a.variant, "--authority", a.authority,
           "--name", a.title if a.full else f"⚡ {a.title}", "--json"]
    if a.brief_handle:
        cmd += ["--brief", a.brief_handle]
    if a.allow_gpt62:
        cmd.append("--allow-gpt62")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    conductor, created, launch_stdout, child_receipt = launch_result(proc.stdout or "")
    out = launch_stdout + (proc.stderr or "")
    shown, watched = launch_output(out)
    if proc.returncode != 0 or not conductor:
        if shown:
            print(shown)
    else:
        for line in shown.splitlines():
            if line.lstrip().startswith(("⚠️", "❌")):
                print(line)

    print(f"{'FULL' if a.full else 'QUICK'} PROGRAM LAUNCHED · {a.title}" if proc.returncode == 0 and conductor else
          f"{'FULL' if a.full else 'QUICK'} PROGRAM CREATED, CONDUCTOR NOT CONFIRMED · {a.title}")
    print(f"  root {root} ({root_uuid}) · job {job}" + (f" · Brief {a.brief_handle or 'none'}" if a.full else f" · route {a.route}") +
          f" · maps {', '.join(map_handles) or 'null'}")
    cond_s = (f"{conductor} ({a.model}#{a.variant})" if conductor else
              f"{created} (created, not bound)" if created else "— (see oc_launch above)")
    if a.full:
        print(f"  Conductor {cond_s}")
    else:
        worker_s = f"{worker_sid} ({a.worker})" if worker_sid else "— (the Conductor starts it)"
        print(f"  worker {worker_s} · Conductor {cond_s}")
    print(f"  look: oc.sh view \"{root}\"")
    if a.full:
        print("Board row: the Manager adds it (a full program)")
    if proc.returncode != 0 or not conductor:
        print(f"  ⚠️  oc_launch exited {proc.returncode}. Inspect first (look, above). The one way to finish is this "
              "same launch again: it starts the Conductor if none was created, binds the Claude or Antigravity Conductor "
              "an earlier attempt created and ignited (checked on the host), and otherwise refuses and writes nothing; "
              "it never starts a second Conductor. (An unbound OpenCode Conductor is bound by hand, as oc_launch printed above.)")
        again = relaunch_command(root, a.model, a.variant, a.authority, a.title, allow_gpt62=a.allow_gpt62,
                                 **({"full": True, "brief": a.brief_handle} if a.full else {}))
        print(f"     {again}")
    if conductor or created:
        print(watched or oc_doorbell.seat_wake_line(conductor or created, oc_doorbell.NO_NOTICE))
    if isinstance(child_receipt, dict):
        rec.update(
            session=child_receipt.get("session"),
            agent=child_receipt.get("agent") or "conductor",
            root=child_receipt.get("root") or root,
            row=child_receipt.get("row"),
            allocation=child_receipt.get("allocation"),
            ignited=child_receipt.get("ignited"),
            bound=child_receipt.get("bound"),
            predecessor=child_receipt.get("predecessor"),
        )
    if proc.returncode == 0 and conductor:
        rec["outcome"] = "ok"
        return 0
    import oc_receipt
    child_outcome = child_receipt.get("outcome") if isinstance(child_receipt, dict) else None
    rec["outcome"] = child_outcome if child_outcome in ("failed", "unknown") else "failed"
    rec["error"] = ((child_receipt.get("error") if isinstance(child_receipt, dict) else None)
                    or oc_receipt.make_error("operation_failed", f"oc_launch exited {proc.returncode}"))
    return oc_kimi_seats.LIMIT_EXIT if proc.returncode == oc_kimi_seats.LIMIT_EXIT else 1


if __name__ == "__main__":
    raise SystemExit(main())
