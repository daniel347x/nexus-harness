#!/usr/bin/env python3
"""oc_quick.py — Destination 2 quick and job-seeded full program birth over Core I-1..I-16 & RB-3.

Writes `programs.birth` (kind='full' on --full else 'quick', excluded_families from required
`--exclusions none|<entry,...>|no-chinese`, started_by from I-3) + Conductor `sessions.seat(case 3,
seat_number=1, first_input=M1)` in ONE `Store.write("state")` (or `("alloc", "state")` when a queue
act is supplied) transaction, confirming M1 delivery via `oc_seat.await_first_input_delivery`
(Desk D-648 point 2, zero timer/poll).

`skyview_declarations` reads ONLY its own arguments (never a landing reader); `check_runtimes`
receives the start's single `oc_backend.backend_for` answer; zero swallowed failures, zero map
inference, zero legacy policy/sensitivity/pointer side channels.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import background_seat_policy  # noqa: E402
import gpt62_launch_guard  # noqa: E402
import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_launch  # noqa: E402
import oc_receipt  # noqa: E402
import oc_seat  # noqa: E402
import oc_seat_posture  # noqa: E402
from conductor_fence import require_conductor_hold  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.store import Store  # noqa: E402

ROOT_TAGS = [
    "prog-root",
    "sift-programs--expand",
    "sift-sessions--suppress",
    "curated--suppress",
    "meta-meta--suppress",
]
ROUTES = ("fork", "fresh", "scouted")
SOL_MODELS = {"standard": "openai/gpt-6.1-sol", "fast": "openai/gpt-6.1-sol-fast"}
# Reserve Claude for Managers and their own forks during the December 16 freeze.
DEFAULT_MODEL, DEFAULT_VARIANT, DEFAULT_WORKER = "openai/gpt-6.1-sol", "xhigh", "quick-sol61-fast-xhigh"
SOL_CONDUCTOR_VARIANT = "xhigh"
QUICK_PAGE = oc_launch.QUICK_PAGE

SKYVIEW_HANDLE = re.compile(
    r"^(?:\[ap:[A-Za-z0-9]+\]|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{8})$",
    re.I,
)


# ------------------------------------------------------------------------------------ pure argument helpers


# @beacon[
#   id=oc-quick@select_models,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Resolve explicit quick-program worker and Conductor model/thinking flags from arguments only without reading runtime or engine state; omitted selectors default to ordinary GPT-6.1 Sol xhigh for the Conductor during the Claude freeze and GPT-6.1 Sol Fast xhigh for the worker.,
# ]
def select_models(
    *,
    worker: str | None = None,
    worker_speed: str | None = None,
    worker_thinking: str | None = None,
    model: str | None = None,
    conductor_speed: str | None = None,
    variant: str | None = None,
) -> tuple[str, str, str]:
    """Validate and resolve worker agent, Conductor model, and Conductor thinking level from own arguments."""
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
    resolved_worker = (
        worker or f"quick-sol61{'-fast' if (worker_speed or 'fast') == 'fast' else ''}-{worker_thinking or 'xhigh'}"
    )
    if not re.fullmatch(r"quick-[a-zA-Z0-9-]+", resolved_worker):
        raise ValueError("--worker must name a quick-* agent, never a dispatched cast agent")
    resolved_model = model or (SOL_MODELS[conductor_speed] if conductor_speed else DEFAULT_MODEL)
    if "#" in resolved_model:
        raise ValueError("--model is provider/model without #thinking; use --variant separately")
    oc_client.parse_model_ref(resolved_model)
    default_variant = DEFAULT_VARIANT if resolved_model.startswith("anthropic/") else SOL_CONDUCTOR_VARIANT
    return resolved_worker, resolved_model, variant or default_variant


def yq(value: Any) -> str:
    """Render a YAML double-quoted scalar or null."""
    return "null" if value is None else json.dumps(str(value), ensure_ascii=False)


# @beacon[
#   id=oc-quick@root_note_text,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compose the data-plane Workflowy root note for a quick or job-seeded full program from explicit arguments only (no control-plane registry rows, no launcher identity scraping).,
# ]
def root_note_text(
    *,
    root: str,
    job: str,
    parent: str,
    route: str | None,
    map_handles: Sequence[str],
    worker: str | None,
    fork_from: str | None,
    before: str | None,
    authority: str,
    state: str,
    worker_sid: str | None,
    record: str | None,
    now: str,
    day: str,
    row: str | None = None,
    skyview: str | None = None,
    full: bool = False,
    brief: str | None = None,
) -> str:
    """Compose the program root's data-plane Workflowy note from explicit arguments only."""
    maps_list = list(map_handles or ())
    if full:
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
            f"    authorization: {{record: {yq(authority)}, date: {yq(day)}}}\n"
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
        f"    authorization: {{record: {yq(authority)}, date: {yq(day)}}}\n"
        "```\n\n"
        "```yaml\n"
        "quick_state:\n"
        f"  job: {yq(job)}\n"
        f"  route: {yq(route)}\n"
        f"  maps: {json.dumps(maps_list, ensure_ascii=False)}\n"
        f"  worker: {yq(worker)}\n"
        + (f"  row: {yq(row)}\n" if row else "")
        + f"  fork_from: {fork}\n"
        f"  state: {yq(state)}\n"
        f"  worker_sessions: {workers}\n"
        f"  record: {yq(record)}\n"
        f"  updated: {yq(now)}\n"
        "```\n"
    )


def leading_json(txt: str) -> dict | None:
    """Decode the leading JSON object of a Workflowy reply."""
    try:
        obj, _ = json.JSONDecoder().raw_decode((txt or "").lstrip())
    except (json.JSONDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def as_ap(value: Any) -> str | None:
    """Normalize an AP-ID reply value to `[ap:CORE]`, or None."""
    s = str(value or "").strip()
    core = oc_backend.ap_core(s)
    if core:
        return f"[ap:{core}]"
    return f"[ap:{s}]" if re.fullmatch(r"[A-Za-z0-9]{4,12}", s) else None


def reply_ap(j: dict) -> str | None:
    return as_ap(j.get("ap_id") or (j.get("detail") or {}).get("ap_id"))


def skyview_declarations(skyview: str | Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Return explicit SkyView declarations strictly from own arguments; reads zero landings or notes."""
    if skyview is None:
        return []
    items = [skyview] if isinstance(skyview, str) else list(skyview)
    found: list[dict[str, Any]] = []
    for index, raw in enumerate(items, start=1):
        value = str(raw or "").strip()
        if not value:
            continue
        if value.lower() in ("none", "null", "n/a", "-"):
            found.append({"index": index, "value": value, "handle": None})
            continue
        match = SKYVIEW_HANDLE.fullmatch(value)
        if not match:
            raise ValueError(f"invalid SkyView handle {value!r}: expected [ap:CORE] or UUID")
        found.append({"index": index, "value": value, "handle": match.group(0)})
    return found


def _map_arguments(values: Sequence[str] | None) -> list[str]:
    """Flatten explicit `--map` arguments only (zero repository/job map inference)."""
    out: list[str] = []
    for item in values or ():
        for part in str(item).split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in out:
                out.append(cleaned)
    return out


# @beacon[
#   id=oc-quick@check_runtimes,
#   slice_labels=opc-basic,opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Validate Conductor and optional quick worker launch choices using the caller's single backend decision and separate intended role directories; preserve the existing checked-role set, exact model and variant behavior, native branches and GPT-6.2 ruling with no client-side quota checks or duplicate routing.,
# ]
def check_runtimes(
    worker: str | None,
    model: str,
    variant: str,
    *,
    conductor_backend: str,
    conductor_directory: str,
    worker_directory: str,
    worker_backend: str | None = None,
    dry_run: bool = False,
    allow_gpt62: bool = False,
    host: Any = None,
) -> dict[str, Any]:
    """Preserve existing role checks and backend choices using each role's explicit intended directory."""
    if conductor_backend not in ("claude", "antigravity", "opencode"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: unsupported conductor_backend {conductor_backend!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if worker and worker_backend not in ("claude", "antigravity", "opencode"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: worker_backend must be supplied for worker {worker!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )

    gpt62_launch_guard.check_launch(f"{model}#{variant}", allow_gpt62=allow_gpt62)

    conductor_choice: dict[str, Any]
    if conductor_backend == "claude":
        conductor_choice = oc_backend.claude_launch_choice(model=model, variant=variant)
        if not dry_run and host is None:
            oc_backend.connect(require_seats=True, wait=False)
    elif conductor_backend == "antigravity":
        conductor_choice = oc_backend.agy_launch_choice(model, variant)
        if not dry_run and host is None:
            oc_backend.connect(require_seats=False, wait=False)
    else:
        parts = oc_backend.model_parts(model)
        conductor_choice = {
            "model": parts["model"],
            "effort": variant,
            "model_ref": f"{parts['provider']}/{parts['model']}#{variant}",
        }
        oc_seat.validate_quick_runtime(
            {"providerID": parts["provider"], "id": parts["model"], "variant": variant},
            directory=conductor_directory,
        )

    worker_choice: dict[str, Any] | None = None
    if worker:
        native = oc_backend.native_quick_worker(worker)
        if native is not None:
            worker_model = f"{native['backend']}/{native['model']}"
            worker_variant = native.get("effort")
            if worker_backend == "antigravity":
                worker_choice = oc_backend.agy_launch_choice(worker_model, worker_variant)
                if not dry_run and host is None:
                    oc_backend.connect(require_seats=False, wait=False)
            elif worker_backend == "claude":
                worker_choice = oc_backend.claude_launch_choice(model=worker_model, variant=worker_variant)
                if not dry_run and host is None:
                    oc_backend.connect(require_seats=True, wait=False)
            else:
                parts = oc_backend.model_parts(worker_model)
                worker_choice = {"model": parts["model"], "effort": worker_variant, "model_ref": worker_model}
        else:
            fm = oc_backend.agent_front_matter(worker)
            if not fm["model"]:
                raise oc_backend.SeatError(
                    f"❌ missing_model: worker agent {worker!r} has no catalog model line",
                    oc_backend.EXIT_ERROR,
                    code="missing_model",
                )
            gpt62_launch_guard.check_launch(fm["model"], agent=worker, allow_gpt62=allow_gpt62)
            parts = oc_backend.model_parts(fm["model"])
            if worker_backend == "claude":
                worker_choice = oc_backend.claude_launch_choice(agent=worker)
                if not dry_run and host is None:
                    oc_backend.connect(require_seats=True, wait=False)
            elif worker_backend == "antigravity":
                worker_choice = oc_backend.agy_launch_choice(
                    f"{parts['provider']}/{parts['model']}", parts["variant"]
                )
                if not dry_run and host is None:
                    oc_backend.connect(require_seats=False, wait=False)
            else:
                ref = {"providerID": parts["provider"], "id": parts["model"]}
                if parts["variant"]:
                    ref["variant"] = parts["variant"]
                oc_seat.validate_quick_runtime(ref, directory=worker_directory, agent=worker)
                worker_choice = {"model": parts["model"], "effort": parts["variant"], "model_ref": fm["model"]}

    return {
        "conductor_backend": conductor_backend,
        "conductor_choice": conductor_choice,
        "worker_backend": worker_backend,
        "worker_choice": worker_choice,
    }


# ------------------------------------------------------------------------------------ Workflowy data-plane helpers


def _workflowy_cls():
    from oc_common import Workflowy

    return Workflowy


async def wf_call(wf: Any, family: str, verb: str, params: dict) -> dict:
    """One Workflowy call → JSON reply; any refusal stops loudly."""
    txt = await wf.call(family, verb, params)
    j = leading_json(txt)
    if j is None:
        raise oc_backend.SeatError(f"❌ {family}.{verb}: unexpected reply: {txt[:300]}", oc_backend.EXIT_ERROR)
    if j.get("success") is False:
        raise oc_backend.SeatError(
            f"❌ {family}.{verb} failed: {json.dumps(j.get('error'), ensure_ascii=False)[:500]}",
            oc_backend.EXIT_ERROR,
        )
    return j


async def resolve(wf: Any, handle: str, what: str) -> dict:
    j = await wf_call(wf, "node", "resolve", {"node_handle": handle})
    if not j.get("match_count") or not j.get("uuid"):
        raise oc_backend.SeatError(
            f"❌ {what} {handle} does not resolve ({j.get('hint') or 'no node'}): nothing written",
            oc_backend.EXIT_ERROR,
        )
    return j


# @beacon[
#   id=oc-quick@resolve_skyview,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Resolve explicit SkyView argument handles via Workflowy node.resolve without reading any landing or scanning job text; collapses duplicates and refuses unknown or conflicting SkyViews.,
# ]
async def resolve_skyview(wf: Any, skyview: str | Sequence[str] | None) -> str | None:
    """Resolve explicit SkyView argument(s) via Workflowy; returns canonical AP/UUID or None."""
    declared = skyview_declarations(skyview)
    named = [d for d in declared if d["handle"]]
    if not named:
        return None
    found: dict[str, str] = {}
    for d in named:
        j = await resolve(wf, d["handle"], "--skyview")
        if j["uuid"] not in found:
            ap = str(j.get("ap_id") or "")
            found[j["uuid"]] = ap if oc_backend.ap_core(ap) else j["uuid"]
    if len(found) > 1:
        raise oc_backend.SeatError(
            f"❌ multiple different SkyViews supplied ({', '.join(found.values())}); pass one --skyview",
            oc_backend.EXIT_ERROR,
        )
    return next(iter(found.values()))


async def check_handles(a: argparse.Namespace) -> dict[str, Any]:
    """Resolve explicit `--parent`, `--map`, and `--skyview` handles before writes (zero map inference)."""
    Workflowy = _workflowy_cls()
    async with Workflowy() as wf:
        parent = await resolve(wf, a.parent, "--parent")
        maps: list[str] = []
        seen: set[str] = set()
        for handle in _map_arguments(getattr(a, "map", None)):
            mp = await resolve(wf, handle, "--map")
            if mp["uuid"] not in seen:
                ap = str(mp.get("ap_id") or "")
                maps.append(ap if oc_backend.ap_core(ap) else mp["uuid"])
                seen.add(mp["uuid"])
        skyview = await resolve_skyview(wf, getattr(a, "skyview", None))
    return {"parent": parent, "maps": maps, "skyview": skyview}


# @beacon[
#   id=oc-quick@create_home,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Create an unstarred Workflowy program root Dock, verbatim job child, and optional full shape Brief child without passing any kind argument to NEXUS.,
# ]
async def create_home(a: argparse.Namespace, job_text: str) -> tuple[str, str, str]:
    """Create unstarred root, verbatim job, and optional full Brief → `(root AP, root uuid, job AP)`."""
    full = bool(getattr(a, "full", False))
    Workflowy = _workflowy_cls()
    async with Workflowy() as wf:
        j = await wf_call(
            wf,
            "anchor",
            "dock.create",
            {
                "name": f"{'PROGRAM' if full else '⚡ QUICK PROGRAM'} · {a.title}",
                "parent_handle": a.parent,
                "local": True,
                "extra_tags": ROOT_TAGS,
            },
        )
        root_uuid = ((j.get("detail") or {}).get("root_node_ids") or [None])[0]
        if not root_uuid:
            raise oc_backend.SeatError(f"❌ dock.create returned no node id: {json.dumps(j)[:300]}", oc_backend.EXIT_ERROR)
        j = await wf_call(wf, "anchor", "point.assign_id", {"node_handle": root_uuid, "ap_id": "auto"})
        root = reply_ap(j)
        if not root:
            raise oc_backend.SeatError(f"❌ assigning root AP-ID returned none: {json.dumps(j)[:300]}", oc_backend.EXIT_ERROR)
        j = await wf_call(
            wf,
            "anchor",
            "point.capture",
            {
                "parent_handle": root_uuid,
                "name": f"{'📋 Job' if full else '⚡ QUICK'} · {a.title}",
                "content": job_text,
                "ap_id": "auto",
                "tags": ["prog-spec--expand"] if full else ["prog-result"],
            },
        )
        job = reply_ap(j)
        if not job:
            raise oc_backend.SeatError(f"❌ capturing job returned no AP-ID: {json.dumps(j)[:300]}", oc_backend.EXIT_ERROR)
        if full and getattr(a, "brief_text", None) is not None:
            j = await wf_call(
                wf,
                "anchor",
                "point.capture",
                {
                    "parent_handle": root_uuid,
                    "name": f"📨 Brief · {a.title} · shape · for -001 · rev 1",
                    "content": a.brief_text,
                    "ap_id": "auto",
                    "tags": ["prog-brief--expand"],
                },
            )
            a.brief_handle = reply_ap(j)
            if not a.brief_handle:
                raise oc_backend.SeatError(
                    f"❌ capturing Brief returned no AP-ID: {json.dumps(j)[:300]}", oc_backend.EXIT_ERROR
                )
    return root, root_uuid, job


# @beacon[
#   id=oc-quick@write_root,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Write the canonical Workflowy data-plane root note via node.edit; never writes a Board row or control-plane state.,
# ]
async def write_root(root: str, note: str) -> None:
    """Write the root's data-plane Workflowy note."""
    Workflowy = _workflowy_cls()
    async with Workflowy() as wf:
        await wf_call(wf, "node", "edit", {"node_handle": root, "note": note, "return_diff": False})


# ------------------------------------------------------------------------------------ core SQLite birth


# @beacon[
#   id=oc-quick@seed_program_birth,
#   slice_labels=opc-program-core,opc-room-api,
#   kind=ast,
#   comment=Write a new open programs row via Core programs.birth (kind='full' on full=True else 'quick', unexpanded excluded_families from --exclusions, started_by from I-3) with zero policy scraping, zero sensitivity inference, and zero swallowed errors.,
# ]
def seed_program_birth(
    program: str,
    *,
    full: bool = False,
    excluded_families: str | Sequence[str],
    title: str | None = None,
    started_by: str | None = None,
    notes_ap: str | None = None,
    skyview_ap: str | None = None,
    brief_ap: str | None = None,
    project_map_ap: str | None = None,
    tx: Any = None,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Write `programs.birth` with `kind='full'` when `full=True` else `'quick'`; any failure raises loudly."""
    return oc_launch.seed_program_birth(
        program,
        kind="full" if full else "quick",
        excluded_families=excluded_families,
        title=title,
        started_by=started_by,
        notes_ap=notes_ap,
        skyview=skyview_ap,
        brief=brief_ap,
        project_map=project_map_ap,
        tx=tx,
        store=store,
        env=env,
        now=now,
    )


# @beacon[
#   id=oc-quick@conductor_launch_fence,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=Fence Conductor callers against their bound program via I-3 session_identity and Room.seat before quick-program mutations with zero exception swallow.,
# ]
def conductor_launch_fence(*, env: Mapping[str, Any] | None = None, room: Room | None = None) -> None:
    """Refuse a retired Conductor before `oc.sh quick` writes anything."""
    require_conductor_hold(environ=env, room=room)


# ------------------------------------------------------------------------------------ orchestration & CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="oc.sh quick",
        description="Launch a quick or job-seeded full program (--full) in one command.",
    )
    ap.add_argument("--parent", metavar="AP", required=True, help="Manager session Dock for program root")
    oc_seat.prose_flag(ap, "--title", metavar="TEXT", required=True, help="short job title")
    ap.add_argument("--job", metavar="FILE", required=True, help="job file copied verbatim as job note")
    ap.add_argument("--exclusions", required=True, help="REQUIRED: none|<entry,...>|no-chinese")
    ap.add_argument("--full", action="store_true", help="job-seeded full program (kind='full', no initial worker)")
    ap.add_argument("--brief-file", metavar="F", help="--full only: Dan's shape Brief (UTF-8 file or -)")
    ap.add_argument("--route", metavar="R", choices=ROUTES, help="worker route: fork | fresh | scouted")
    oc_seat.prose_flag(ap, "--authority", metavar="TEXT", required=True, help="launch authority reference")
    ap.add_argument("--skyview", action="append", default=None, help="explicit SkyView AP/UUID handle")
    maps = ap.add_mutually_exclusive_group()
    maps.add_argument("--map", action="extend", nargs="+", metavar="AP", help="explicit Project Map AP(s)")
    maps.add_argument("--no-map", action="store_true", help="record no Project Maps")
    ap.add_argument("--fork-from", metavar="SID", help="fork route: source session id")
    ap.add_argument("--before", metavar="MSG", help="fork route: explicit message id to fork before")
    ap.add_argument("--worker", metavar="AGENT", help=f"quick-* worker (default {DEFAULT_WORKER})")
    ap.add_argument("--worker-speed", metavar="S", choices=tuple(SOL_MODELS), help="Sol worker speed")
    ap.add_argument("--worker-thinking", metavar="L", choices=oc_seat.VARIANTS, help="worker thinking level")
    ap.add_argument("--row", metavar="CODE", help="optional cast row code")
    conductor = ap.add_mutually_exclusive_group()
    conductor.add_argument("--model", help=f"Conductor model (default {DEFAULT_MODEL})")
    conductor.add_argument("--conductor-speed", metavar="S", choices=tuple(SOL_MODELS), help="Sol Conductor speed")
    thinking = ap.add_mutually_exclusive_group()
    thinking.add_argument("--variant", metavar="LVL", choices=oc_seat.VARIANTS, help=f"Conductor thinking (default {DEFAULT_VARIANT})")
    thinking.add_argument("--conductor-thinking", metavar="L", dest="variant", choices=oc_seat.VARIANTS, help="alias for --variant")
    ap.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    ap.add_argument("--allow-concurrent-neon", action="store_true", help="opt in to concurrent Neon worker")
    ap.add_argument("--no-wait", action="store_true", help="skip awaiting M1 delivery confirmation")
    ap.add_argument("--dry-run", action="store_true", help="validate and print plan; no writes")
    ap.add_argument("--json", action="store_true", help="emit JSON output")
    return ap


# @beacon[
#   id=oc-quick@_run_quick,
#   slice_labels=opc-basic,opc-agents-prompts,
#   kind=ast,
#   comment=Validate quick/full flags and exclusions with one backend decision per start; preserve Neon/background policy strictly above existing preflight and truthful dry-run fork deferral/checks. Read Conductor and worker owner destinations before that preflight and reuse captured worker_directory at fresh OpenCode create. Preserve pre-birth fork admission or one chooser with refusal/meter/stderr effects and pre-write Conductor caller/X11 admission before Workflowy root/job creation. On fresh/fork, commit seed_program_birth and dispatch the worker first, write and acknowledge the Workflowy root note once with worker_res['session'] and state='running', then seat the Conductor via oc_launch.launch_seeded; on scouted/--full, write and acknowledge the root note once before oc_launch.birth_program.,
# ]
def _run_quick(
    ap: argparse.ArgumentParser,
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    queue_act: Callable[[Any], Any] | None = None,
    config_path: Path | str | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Launch through existing owners, sharing intended destinations between preflight and fresh create."""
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

    try:
        a.worker, a.model, a.variant = select_models(
            worker=a.worker,
            worker_speed=a.worker_speed,
            worker_thinking=a.worker_thinking,
            model=a.model,
            conductor_speed=a.conductor_speed,
            variant=a.variant,
        )
        if a.full:
            a.worker = None
        skyview_declarations(a.skyview)
    except ValueError as err:
        ap.error(str(err))

    excluded_families = oc_launch.parse_exclusions(a.exclusions)
    job_text = oc_seat.read_text_source(a.job, strip=not a.full)
    a.brief_text, a.brief_handle = None, None
    if a.brief_file is not None:
        a.brief_text = oc_seat.read_text_source(a.brief_file, strip=False)
    if a.route == "fork" and not a.fork_from:
        raise oc_backend.SeatError("❌ --fork-from is required on the fork route", oc_backend.EXIT_ERROR)
    if a.route != "fork" and (a.fork_from or a.before):
        raise oc_backend.SeatError(
            f"❌ --fork-from / --before belong to the fork route, not {a.route!r}", oc_backend.EXIT_ERROR
        )

    # Single backend_for call per start (RB-3), passed directly into policy guard and check_runtimes.
    conductor_backend = oc_backend.backend_for(a.model)
    worker_backend = oc_backend.backend_for(a.worker) if (not a.full and a.route == "fresh" and a.worker) else None

    # R3(b): Enforce declared background policy and explicit Neon opt-in STRICTLY ABOVE check_runtimes.
    bg_neon_allowed = True
    if not a.full and a.route in ("fresh", "fork"):
        try:
            bg_neon_allowed = background_seat_policy.neon_allowed(
                own=background_seat_policy.Classification(row=a.row, launcher="oc_quick.worker"),
                path=provider_data_path,
            )
        except background_seat_policy.BackgroundSeatError as exc:
            raise oc_backend.SeatError(f"❌ {exc}", oc_backend.EXIT_ERROR, code=exc.code) from exc
    if not a.full and a.route == "fresh" and worker_backend == "antigravity":
        if not bg_neon_allowed:
            raise oc_backend.SeatError(
                f"❌ neon_forbidden_for_background: worker {a.worker!r} routes to antigravity "
                f"for background row {a.row!r}",
                oc_backend.EXIT_ERROR,
                code="neon_forbidden_for_background",
            )
        if not a.allow_concurrent_neon:
            raise oc_backend.SeatError(
                f"❌ concurrent_neon_worker_requires_opt_in: worker {a.worker!r} routes to antigravity; "
                "pass --allow-concurrent-neon or use --route scouted",
                oc_backend.EXIT_ERROR,
                code="concurrent_neon_worker_requires_opt_in",
            )

    conductor_directory = str(oc_launch.CONDUCTOR_CWD)
    worker_directory = str(oc_seat.QUICK_DIR)
    check_runtimes(
        a.worker if (not a.full and a.route == "fresh") else None,
        a.model,
        a.variant,
        conductor_backend=conductor_backend,
        conductor_directory=conductor_directory,
        worker_directory=worker_directory,
        worker_backend=worker_backend,
        dry_run=a.dry_run,
        allow_gpt62=a.allow_gpt62,
        host=host,
    )

    if a.dry_run:
        fork_base_engine: str | None = None
        if a.full or a.route == "scouted":
            concurrent_neon_check = "not_applicable"
        elif a.route == "fresh":
            concurrent_neon_check = "checked" if worker_backend == "antigravity" else "ladder_deferred_in_dry_run"
        elif room is not None or store is not None:
            check_room = room if room is not None else Room.over(store)
            dry_base = oc_seat._require_room_session(check_room, a.fork_from, live=False)
            fork_base_engine = dry_base["engine"]
            try:
                background_seat_policy.check_launch(
                    backend=fork_base_engine,
                    own=background_seat_policy.Classification(row=a.row, launcher="oc_quick.worker"),
                    source_seat=dry_base.get("seat"),
                    source_row=dry_base.get("row"),
                    path=provider_data_path,
                )
            except background_seat_policy.BackgroundSeatError as exc:
                raise oc_backend.SeatError(f"❌ {exc}", oc_backend.EXIT_ERROR, code=exc.code) from exc
            if fork_base_engine == "antigravity" and not a.allow_concurrent_neon:
                raise oc_backend.SeatError(
                    f"❌ concurrent_neon_worker_requires_opt_in: fork base {a.fork_from!r} uses engine "
                    "'antigravity'; pass --allow-concurrent-neon or use --route scouted",
                    oc_backend.EXIT_ERROR,
                    code="concurrent_neon_worker_requires_opt_in",
                )
            concurrent_neon_check = "checked"
        else:
            fork_base_engine = None
            concurrent_neon_check = "deferred_no_store_in_dry_run"

        day, now = datetime.now().strftime("%Y-%m-%d"), datetime.now().strftime("%Y-%m-%d %H:%M")
        maps = [] if a.no_map else _map_arguments(a.map)
        skyview_list = [d["handle"] for d in skyview_declarations(a.skyview) if d["handle"]]
        skyview = skyview_list[0] if skyview_list else None
        plan = {
            "ok": True,
            "dry_run": True,
            "kind": "full" if a.full else "quick",
            "title": a.title,
            "excluded_families": excluded_families,
            "conductor_backend": conductor_backend,
            "model": a.model,
            "variant": a.variant,
            "worker": a.worker,
            "worker_backend": worker_backend,
            "allow_concurrent_neon": bool(a.allow_concurrent_neon),
            "concurrent_neon_check": concurrent_neon_check,
            "maps": maps,
            "skyview": skyview,
            "root_note": root_note_text(
                root="[ap:ROOT]",
                job="[ap:JOB]",
                parent=a.parent,
                route=a.route,
                map_handles=maps,
                worker=a.worker,
                fork_from=a.fork_from,
                before=a.before,
                authority=a.authority,
                state="seeded" if (a.full or a.route == "scouted") else "running",
                worker_sid=None,
                record=None,
                now=now,
                day=day,
                row=a.row,
                skyview=skyview,
                full=a.full,
                brief="[ap:BRIEF]" if a.brief_text is not None else None,
            ),
        }
        if a.route == "fork":
            plan["fork_base_engine"] = fork_base_engine
        return 0, plan

    conductor_launch_fence(env=env, room=room)
    found = asyncio.run(check_handles(a))
    parent_uuid = found["parent"]["uuid"]
    map_handles = [] if a.no_map else found["maps"]
    skyview = found.get("skyview")

    need_worker = not a.full and a.route in ("fresh", "fork")
    target_store: Store | None = store
    target_room: Room | None = room
    owned = False
    fork_base_row: dict[str, Any] | None = None
    initial_choice: oc_seat_posture.SeatChoice | None = None
    seen_passed: set[tuple[Any, ...]] = set()
    sent_meter_keys: set[str] = set()
    if need_worker:
        target_store, target_room, owned = oc_launch._open_store_and_room(store=store, room=room)
    try:
        if need_worker:
            assert target_store is not None and target_room is not None
            if a.route == "fork":
                fork_base_row = oc_seat._require_room_session(target_room, a.fork_from, live=False)
                try:
                    background_seat_policy.check_launch(
                        backend=fork_base_row["engine"],
                        own=background_seat_policy.Classification(row=a.row, launcher="oc_quick.worker"),
                        source_seat=fork_base_row.get("seat"),
                        source_row=fork_base_row.get("row"),
                        path=provider_data_path,
                    )
                except background_seat_policy.BackgroundSeatError as exc:
                    raise oc_backend.SeatError(f"❌ {exc}", oc_backend.EXIT_ERROR, code=exc.code) from exc
                if fork_base_row["engine"] == "antigravity" and not a.allow_concurrent_neon:
                    raise oc_backend.SeatError(
                        f"❌ concurrent_neon_worker_requires_opt_in: fork base {a.fork_from!r} uses engine "
                        "'antigravity'; pass --allow-concurrent-neon or use --route scouted",
                        oc_backend.EXIT_ERROR,
                        code="concurrent_neon_worker_requires_opt_in",
                    )
            else:
                initial_choice = oc_seat._choose_seat_with_effects(
                    store=target_store,
                    room=target_room,
                    role="worker",
                    program=None,
                    agent=a.worker,
                    model=None,
                    variant=None,
                    neon_allowed=bg_neon_allowed,
                    concurrent_neon_allowed=bool(a.allow_concurrent_neon),
                    exclusions=excluded_families,
                    catalog=catalog,
                    env=env,
                    seen_passed=seen_passed,
                    sent_meter_keys=sent_meter_keys,
                )

        worker_res: dict[str, Any] | None = None
        if need_worker:
            assert target_store is not None and target_room is not None
            caller_id = oc_launch._attest_caller_id(env)
            _, _, cond_canonical_model, _ = oc_launch._resolve_model_and_engine(
                a.model,
                a.variant,
                allow_gpt62=a.allow_gpt62,
                engine=conductor_backend,
            )
            eff_catalog = oc_seat.load_provider_catalog() if catalog is None else catalog
            oc_launch._admit_conductor_exclusions(
                excluded_families,
                canonical_model=cond_canonical_model,
                catalog=eff_catalog,
            )

            root, root_uuid, job = asyncio.run(create_home(a, job_text))
            seed_program_birth(
                root,
                full=False,
                excluded_families=excluded_families,
                title=a.title,
                started_by=caller_id,
                skyview_ap=skyview,
                project_map_ap=map_handles[0] if map_handles else None,
                store=target_store,
                env=env,
            )
            if a.route == "fork":
                assert fork_base_row is not None
                base_row = fork_base_row
                w_engine = base_row["engine"]
                if w_engine == "opencode":
                    w_model = None
                    w_effort = None
                    w_base_effort = base_row.get("effort")
                else:
                    w_model, w_effort = oc_seat._resolve_fork_model_and_effort(
                        w_engine,
                        base_row=base_row,
                        explicit_model=None,
                        explicit_variant=None,
                        label=f"fork base {a.fork_from!r}",
                    )
                    w_base_effort = None
                worker_res = oc_seat.dispatch_two_tx(
                    store=target_store,
                    room=target_room,
                    engine=w_engine,
                    role="worker",
                    program=root,
                    socket=job,
                    body=f"Your socket is {job}: read it in full and follow it.\n{oc_seat._covering_stop_instruction(1)}",
                    m1_key=f"quick-worker:{root}:{job}",
                    model=w_model,
                    requested_model=w_model,
                    variant=w_effort,
                    base_effort=w_base_effort,
                    title=a.title,
                    row=a.row,
                    close_on_done=1,
                    no_wait=a.no_wait,
                    env=env,
                    catalog=eff_catalog,
                    host=host,
                    fork_base=a.fork_from,
                    before=a.before,
                )
            else:
                def _attempt_fresh_worker(
                    choice: oc_seat_posture.SeatChoice,
                    merged_pool_read: dict[str, Any] | None,
                    record_refusal: bool,
                ) -> dict[str, Any]:
                    chosen_engine = oc_seat._route_once(choice.agent, choice.model)
                    validated = oc_seat._validate_engine_launch_choice(
                        chosen_engine,
                        agent=choice.agent,
                        model=choice.model,
                        variant=choice.variant,
                        allow_gpt62=a.allow_gpt62,
                    )
                    eff_model = validated["canonical_model"] if chosen_engine in ("claude", "antigravity") else choice.model
                    eff_req_model = validated["canonical_model"]
                    eff_effort = validated["effort"] if chosen_engine in ("claude", "antigravity") else choice.variant
                    eff_agent = validated.get("agent") or choice.agent
                    eff_cwd = worker_directory if chosen_engine == "opencode" else (
                        str(oc_seat.QUICK_DIR) if chosen_engine == "claude" else None
                    )
                    eff_prompt = oc_seat._compose_system_prompt(chosen_engine, mode="quick", agent=eff_agent)
                    return oc_seat.dispatch_two_tx(
                        store=target_store,
                        room=target_room,
                        engine=chosen_engine,
                        role="worker",
                        program=root,
                        socket=job,
                        body=f"Your socket is {job}: read it in full and follow it.\n{oc_seat._covering_stop_instruction(1)}",
                        m1_key=f"quick-worker:{root}:{job}",
                        agent=eff_agent,
                        model=eff_model,
                        requested_model=eff_req_model,
                        requested_ladder=choice.ladder,
                        requested_rung=choice.rung,
                        variant=eff_effort,
                        title=a.title,
                        row=a.row,
                        close_on_done=1,
                        no_wait=a.no_wait,
                        env=env,
                        catalog=eff_catalog,
                        host=host,
                        cwd=eff_cwd,
                        system_prompt=eff_prompt,
                        pool=choice.pool,
                        pool_read=merged_pool_read,
                        config_path=config_path,
                        provider_data_path=provider_data_path,
                        openrouter_preflight_reader=openrouter_preflight_reader,
                        record_refusal=record_refusal,
                    )

                _choice, worker_res = oc_seat._walk_choose_seat_and_start(
                    store=target_store,
                    room=target_room,
                    role="worker",
                    program=root,
                    agent=a.worker,
                    model=None,
                    variant=None,
                    neon_allowed=bg_neon_allowed,
                    concurrent_neon_allowed=bool(a.allow_concurrent_neon),
                    catalog=eff_catalog,
                    env=env,
                    provider_data_path=provider_data_path,
                    initial_choice=initial_choice,
                    seen_passed=seen_passed,
                    sent_meter_keys=sent_meter_keys,
                    start_fn=_attempt_fresh_worker,
                )

            worker_sid = worker_res["session"]
            day, now = datetime.now().strftime("%Y-%m-%d"), datetime.now().strftime("%Y-%m-%d %H:%M")
            note = root_note_text(
                root=root,
                job=job,
                parent=parent_uuid,
                route=a.route,
                map_handles=map_handles,
                worker=a.worker,
                fork_from=a.fork_from,
                before=a.before,
                authority=a.authority,
                state="running",
                worker_sid=worker_sid,
                record=None,
                now=now,
                day=day,
                row=a.row,
                skyview=skyview,
                full=False,
                brief=None,
            )
            asyncio.run(write_root(root, note))
            birth_res = oc_launch.launch_seeded(
                program=root,
                kind="quick",
                model=a.model,
                variant=a.variant,
                title=a.title,
                job=job,
                allow_gpt62=a.allow_gpt62,
                no_wait=a.no_wait,
                engine=conductor_backend,
                queue_act=queue_act,
                store=target_store,
                room=target_room,
                host=host,
                catalog=eff_catalog,
                env=env,
            )
        else:
            root, root_uuid, job = asyncio.run(create_home(a, job_text))
            day, now = datetime.now().strftime("%Y-%m-%d"), datetime.now().strftime("%Y-%m-%d %H:%M")
            note = root_note_text(
                root=root,
                job=job,
                parent=parent_uuid,
                route=a.route,
                map_handles=map_handles,
                worker=a.worker,
                fork_from=a.fork_from,
                before=a.before,
                authority=a.authority,
                state="seeded",
                worker_sid=None,
                record=None,
                now=now,
                day=day,
                row=a.row,
                skyview=skyview,
                full=a.full,
                brief=a.brief_handle,
            )
            asyncio.run(write_root(root, note))
            birth_res = oc_launch.birth_program(
                program=root,
                kind="full" if a.full else "quick",
                exclusions=excluded_families,
                model=a.model,
                variant=a.variant,
                title=a.title,
                briefs=[a.brief_handle] if a.brief_handle else (),
                job=None if a.full else job,
                skyview=skyview,
                brief_ap=a.brief_handle,
                project_map=map_handles[0] if map_handles else None,
                allow_gpt62=a.allow_gpt62,
                no_wait=a.no_wait,
                engine=conductor_backend,
                queue_act=queue_act,
                store=target_store,
                room=target_room,
                host=host,
                catalog=catalog,
                env=env,
            )
    finally:
        if owned and target_store is not None:
            oc_launch._close_if_owned(target_store, owned)

    return 0, {
        "ok": True,
        "root": root,
        "root_uuid": root_uuid,
        "job": job,
        "brief": a.brief_handle,
        "kind": birth_res["kind"],
        "conductor": birth_res,
        "worker": worker_res,
    }


# @beacon[
#   id=oc-quick@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=CLI entry point for quick and full program birth over Core programs.birth + sessions.seat case 3 + Desk D-648 point 2 M1 delivery watch with loud SeatError reporting and JSON output.,
# ]
def main(
    argv: list[str] | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    try:
        rc, payload = _run_quick(ap, a, store=store, room=room, host=host, catalog=catalog, env=env)
    except oc_backend.SeatError as err:
        if a.json:
            oc_receipt.emit_receipt(
                "unknown" if (err.lost or err.exit_code == oc_backend.EXIT_UNKNOWN) else "failed",
                error=oc_receipt.make_error(err),
                agent="conductor",
            )
        else:
            oc_backend.report(err, sys.stderr)
        return err.exit_code

    if a.json:
        print(json.dumps(payload, ensure_ascii=False))
    elif payload.get("dry_run"):
        print(f"DRY RUN · {payload['kind'].upper()} PROGRAM · {payload['title']} · {payload['model']}#{payload['variant']} ({payload['conductor_backend']})")
    else:
        cond = payload["conductor"]
        print(
            f"{payload['kind'].upper()} PROGRAM LAUNCHED · {payload['root']} · job {payload['job']} "
            f"· Conductor {cond['session']} (-{int(cond['seat_number']):03d}, M-{cond['message_id']})"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
