"""Visible Boom reconnaissance and render-only context selection, not a run owner.

``gather_research(run, bundle, packet=None, wf=None, progress=None)`` is the async
adapter used by oc_view_run. It prepares host-readable inputs, captures a child
socket below the owner's research answer AP, starts one registered quick seat
(default ``quick-grok47sub-high``; model and level come from that agent's file),
and renders its file manifest through oc_pack. It never writes an
account, publishes an answer, owns a cache, or decides whether research is due.
The caller still supplies orientation, the prior model account, current material
and the effective hint to the one sealed writer.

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

import oc_common as common
import oc_pack as pack
import oc_seat as seat


DEFAULT_RESEARCH_AGENT = "quick-grok47sub-high"
RESEARCH_AGENT_ENV = "OC_VIEW_RESEARCH_AGENT"
# A Grok start refusal falls back here once. Never the CAST row's Sol fallback.
GROK_START_FALLBACK = "quick-glm53sub-high"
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


# @beacon[
#   id=oc-view-research@research_agent_choice,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Resolves the research investigator from an explicit name, OC_VIEW_RESEARCH_AGENT or quick-grok47sub-high; an unknown name warns and uses the default, never refuses.,
# ]
def research_agent_choice(value=None) -> str:
    """The investigator for this research call. A missing name is the env, then the built-in default.

    An unknown or non-quick name warns on stderr and uses the next default (a valid env agent, else
    Grok). This never raises: a headless boom must not stop because a flag was mistyped.
    """
    explicit = (value or "").strip() if value is not None else ""
    env = (os.environ.get(RESEARCH_AGENT_ENV) or "").strip()
    if explicit:
        if _registered_quick(explicit):
            return explicit
        fallback = env if _registered_quick(env) else DEFAULT_RESEARCH_AGENT
        print(f"⚠️  research agent {explicit!r} is not a registered quick agent; using {fallback}", file=sys.stderr)
        return fallback
    if env and _registered_quick(env):
        return env
    if env:
        print(f"⚠️  research agent {env!r} is not a registered quick agent; using {DEFAULT_RESEARCH_AGENT}",
              file=sys.stderr)
    return DEFAULT_RESEARCH_AGENT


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
            "fallback": bool(launch.get("fallback"))}


def investigator_line(info) -> str | None:
    """One provenance sentence naming the investigator's actual model, or None when research did not run."""
    if not isinstance(info, dict) or not (info.get("model") or info.get("agent")):
        return None
    model, effort, agent = info.get("model"), info.get("effort"), info.get("agent")
    pinned = f"{model}:{effort}" if model and effort else (model or agent)
    who = f"{pinned} ({agent})" if agent and pinned != agent else pinned
    if info.get("fallback") and info.get("requested") and info.get("requested") != agent:
        return f"Investigated by {who}; {info['requested']} refused at start, fell back once"
    return f"Investigated by {who}"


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


def _same_key_delta(run: dict) -> bool:
    previous = run.get("previous") or {}
    return (run.get("kind") == "delta" and previous.get("mode", "research") == "research"
            and previous.get("hint") == run.get("hint"))


def _source_catalog(bundle: dict) -> dict:
    return {key: _identities_only(bundle[key]) for key in
            ("items", "inventory", "coverage", "measurements", "cut", "registry", "purposeFingerprint", "watermark", "dependencies")
            if key in bundle}


# @beacon[
#   id=oc-view-research@prepare_research,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Prepares one manifest hand-off with a deterministic delta or baseline and changed-focus packet correspondence inputs without source rereads.,
# ]
def prepare_research(run: dict, bundle: dict, *, packet: dict | None = None) -> dict:
    """Write this run's input files and return the gatherer's authoritative prompt.

    There is exactly one output manifest path. Same-key deltas have exactly one
    prepared-delta.txt containing the owner's already-collected changes. Prior
    packet material and the fresh identities-only inventory are separate inputs,
    so an earlier question's omissions cannot masquerade as complete coverage.
    """
    scratch = pack.host_path(str(run["scratch"]))
    if not scratch.is_absolute():
        raise ResearchError("Research scratch must be an absolute host-readable directory.", scratch=str(scratch))
    scratch.mkdir(parents=True, exist_ok=True)
    manifest_path = str(scratch / "research-manifest.txt")
    delta = _same_key_delta(run)
    baseline_path = _write(scratch / ("prepared-delta.txt" if delta else "selected-baseline.txt"),
                           str(bundle.get("text") or ""))
    _write(Path(baseline_path + ".provenance.json"), _json(_source_catalog(bundle)))
    inventory = bundle.get("inventory", bundle.get("items", []))
    inventory_path = _write(scratch / "fresh-identities.json", _json(_identities_only(inventory)))
    current = bundle.get("currentText") or bundle.get("current") or ""
    current_path = _write(scratch / "current-context.txt", current if isinstance(current, str) else _json(current))
    previous_path = _write(scratch / "prior-account.json", _json(run.get("previous") or {}))
    packet = packet if packet and not run.get("regather") else None
    packet_path = None
    packet_catalog = None
    changed_hint = False
    if packet:
        packet_path = _write(scratch / "previous-gathering.txt", str(packet.get("text") or ""))
        catalog = _identities_only({key: value for key, value in packet.items() if key != "text"})
        packet_catalog = _write(scratch / "previous-gathering.json", _json(catalog))
        _write(Path(packet_path + ".provenance.json"), _json(catalog))
        known, old_hint = _packet_hint(packet)
        changed_hint = not known or old_hint != run.get("hint")

    title = str(run.get("title") or run.get("target") or run.get("program") or "program")
    target = str(run.get("target") or run.get("program"))
    launcher = shlex.quote(str(Path(__file__).resolve().with_name("oc.sh")))
    prompt = [
        "You are a QUICK WORKER doing Boom research: source selection for a separate sealed writer, not the final account.",
        f"Research target: {title} ({target}). Run: {run['runId']}.",
        "Purpose: help Dan recover the program's purpose, journey and substantial remaining work before its current tip, "
        "and give the writer the best relevant evidence for his question. Read purpose/SkyView and current Brief material "
        "in the selected baseline; they frame the research, not authority to change the program.",
        f"Output manifest: {manifest_path}",
        f"Fresh identities-only inventory (no AP bodies): {inventory_path}",
        f"Deterministic source coverage, measurements and cut index: {baseline_path}.provenance.json",
        f"Prior model account and successful cut, for orientation rather than source truth: {previous_path}",
        f"Newest current Conductor/primary-worker context: {current_path}",
    ]
    if delta:
        prompt += [
            "This is a same-key research delta with an unchanged effective hint. The owner already collected changed "
            "program APs, overlays, current context, measurements and source qualifications into one prepared file. "
            "Do not reread those APs merely to recreate this update.",
            "Read this prepared update once. Unless additional investigation would noticeably improve the context, "
            "approve it unchanged for the summarizer by writing this one manifest line:",
            f"file {baseline_path}",
            "Do not redo the research that led to the existing account. If the update exposes an omission or newly "
            "relevant older/outside material, supplement it where useful; deeper investigation is genuinely allowed.",
        ]
    else:
        prompt.append(f"Selected deterministic baseline packet, with source bodies and qualifications: {baseline_path}")
    if packet:
        prompt += [
            f"Last self-contained full gathering, available by file: {packet_path}",
            f"Its prior manifest, source identities/windows/versions and coverage: {packet_catalog}",
            "The previous gathering is reusable evidence, never an assurance of completeness. Correspond its included "
            "identities and full/partial windows against the fresh identities-only inventory; fill missing, stale or "
            "insufficient sources for today's question. If matching is brittle, regather the relevant material. Use "
            "catalogue files instead of ingesting the entire large packet at every step.",
            ("The stored gathering's hint differs from the current hint, or its served hint is unknown. This applies in "
             "every direction: none to hint, hint to none, and hint A to hint B. Explicit coverage correspondence and "
             "filling stale/missing/partial sources are required; do not assume the previous focus included everything."
             if changed_hint else "The stored gathering served this same hint; reuse established evidence and supplement where useful."),
            "New Conductor messages do not invalidate reusable packet material. They are current context, not a reason "
            "to redo earlier research. A different shared gathering focus also does not erase this account's own research history.",
        ]
    elif run.get("regather"):
        prompt.append("This run explicitly regathers from current sources; do not substitute an older cached gathering.")
    prompt += [
        "Read-only sources are unrestricted: APs anywhere, archived handles and line windows, reports/sockets, saved "
        "searches/sifts/estates, Project Maps/documentation, repository files/code, native session histories and useful "
        "references. Follow maps and slices for mapped code; distinguish primary snippets from named worktree bytes "
        "and record observed revisions/hashes when consequential. Outside evidence is allowed when it improves context.",
        f"You may ask questions ONLY of this target's current Conductor through `bash {launcher} ask "
        f"{shlex.quote(target)} --max 540` and the recorded Q&A path. On exit 2, use its --wait-on line rather than "
        "resending. Include the answer/source in context, labelled as a Conductor answer rather than independently "
        "checked evidence. No steers, rulings, direction, acceptance or changes to the target's work.",
        "Write only your own scratch artifacts, own socket receipt, permitted helper artifacts and recorded Q&A. "
        "Useful legwork helpers may follow the harness's current CAST rules. Never write target/source/code records, "
        "move archives, refresh map/cache, restart a service or open a visible browser.",
        "The hand-off is the one UTF-8 manifest file above, using existing oc_pack grammar in chronological source order: "
        "ap HANDLE for a whole note; file ABSOLUTE_PATH for saved actual material; render FAMILY VERB JSON for a read "
        "or exact line window; map/skyview/dock/estate/symbol/text/note also retain their existing meanings. One-based "
        "start_line/end_line are inclusive; offset/limit are zero-based skip/count. Whole APs must not be silent guard excerpts.",
        "For archived descendants of a live subtree, use an archive-inclusive generic render, not the archive-unaware "
        "ap subtree shortcut. Preserve archive labels, source line numbers, clocks, selected/omitted reasons and gaps.",
        "Save search/sift/estate/render reports out of band, then include their actual text with file. A render with "
        "output_file returns an acknowledgement, NOT a source body. node.search has no output_file. Preserve query, "
        "scope, exact parameters and page completeness, paging when completeness matters. A saved result describes "
        "that search then, not completeness for a different question. A <saved file>.provenance.json sidecar can carry "
        "these facts, source windows/clocks/archive origin and coverage/dependencies for the renderer.",
        "Short source-linked road signs are useful; do not draft the final answer or copy source prose into a new "
        "summary instead of selecting it. The owner always adds orientation, prior base on a delta, newest current "
        "material and the effective hint; you do not publish an account or write the answer AP. After saving the manifest, "
        "put a brief selection/recovery receipt under ## Result in your own socket.",
        "Optimize elapsed time without weakening evidence. There is no new context cap, read quota or total research deadline.",
        "Effective hint (JSON, null means none): " + json.dumps(run.get("hint"), ensure_ascii=True),
    ]
    return {"prompt": "\n\n".join(prompt) + "\n", "manifestPath": manifest_path,
            "baselinePath": baseline_path, "packetPath": packet_path, "inventoryPath": inventory_path,
            "currentPath": current_path, "priorPath": previous_path, "changedHint": changed_hint,
            "sameKeyDelta": delta, "logPath": str(scratch / "gatherer.log")}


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
            row = {"order": order, "kind": kind, "locator": locator, "note": note, "status": "rendered"}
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
    text = pack.compose(name, sections, "Selected research evidence in source order; gaps and qualifications are not empty sources.")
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
    return {"text": text, "items": items, "coverage": merged, "dependencies": dependencies, "manifest": manifest}


def _gathering_action(run, prepared, items):
    if run.get("regather"):
        return "regather"
    if prepared["sameKeyDelta"]:
        return "supplement"
    evidence = [row for row in items if row["kind"] != "text" and row["status"] != "missing"]
    uses_packet = any(row["kind"] == "file" and row["locator"] == prepared["packetPath"] for row in evidence)
    if uses_packet:
        return "reuse" if all(row["kind"] == "file" and row["locator"] == prepared["packetPath"] for row in evidence) else "supplement"
    return "regather"


def _launch_gatherer(agent, *, socket, title, log_path, allocated, session_known):
    """Start the chosen seat. A Grok refusal before any session id falls back once to GLM, never to GPT."""
    requested = agent
    launch = research_launch(agent)
    try:
        sid = _start_one(launch, socket=socket, title=title, log_path=log_path, allocated=allocated)
    except (SystemExit, Exception) as error:
        if session_known() or not _grok_launch(launch) or not _start_refusal(error) or not _registered_quick(GROK_START_FALLBACK):
            raise
        print(f"⚠️  {requested} refused at start ({error}); falling back once to {GROK_START_FALLBACK}, not to GPT",
              file=sys.stderr)
        launch = research_launch(GROK_START_FALLBACK)
        try:
            sid = _start_one(launch, socket=socket, title=title, log_path=log_path, allocated=allocated)
        except (SystemExit, Exception) as fallback_error:
            raise SystemExit(f"{requested} refused at start ({error}); fallback {GROK_START_FALLBACK} also failed: "
                             f"{fallback_error}") from fallback_error
        launch["fallback"] = True
    launch["requested"] = requested
    launch.setdefault("fallback", False)
    return sid, launch


def _start_one(launch, *, socket, title, log_path, allocated):
    return _quiet_call(log_path, seat.start_quick, allocated=allocated, agent=launch["agent"], socket=socket,
                       model=launch["model"], variant=launch["variant"], program=None, parent_seat=None,
                       lookup_conductor=False, map_handles=[], title=title)


def _existing_inputs(run: dict) -> dict:
    """Adopt only the owner's explicit same-cycle collect request, never infer it."""
    known = {key: run.get(key) for key in ("sessionId", "gathererSocket", "manifestPath")}
    if not all(known.values()):
        raise ResearchError("Collect-existing research needs this cycle's recorded seat, socket and manifest identities.", **known)
    scratch = pack.host_path(str(run["scratch"]))
    inputs = dict(run.get("gathererInputs") or {})
    delta = inputs.get("sameKeyDelta", _same_key_delta(run))
    packet = scratch / "previous-gathering.txt"
    return {"sameKeyDelta": delta, "changedHint": inputs.get("changedHint", False),
            "baselinePath": inputs.get("baselinePath") or str(scratch / ("prepared-delta.txt" if delta else "selected-baseline.txt")),
            "packetPath": inputs.get("packetPath") or (str(packet) if packet.is_file() and not run.get("regather") else None),
            **inputs, "manifestPath": str(pack.host_path(str(known["manifestPath"]))),
            "logPath": str(pack.host_path(str(run.get("logPath") or inputs.get("logPath") or scratch / "gatherer.log")))}


# @beacon[
#   id=oc-view-research@gather_research,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Starts or explicitly recollects one visible programless quick research seat (default Grok 4.7; a Grok start refusal falls back once to GLM, never to GPT) then returns its rendered manifest, native usage and investigator provenance without writing an account.,
# ]
async def gather_research(run: dict, bundle: dict, *, packet=None, wf=None, progress=None) -> dict:
    """Gather selected actual bodies for oc_view_run's existing render/write tail.

    Only the gatherer child socket is captured here. Account cache, sealed
    generation, answer-AP publication and terminal readiness belong to the caller.
    A missing manifest after a stopped gatherer is a failure, never approval.
    Explicit resumeGatherer collects the same recorded seat and leaves all input
    files unchanged. A stale sessionId alone never implies a resume or a new run.
    The investigator is ``run['researchAgent']`` when the caller resolved one, else
    the flag/env/default choice. Its model and level come from the agent file.
    A Grok start that refuses before a session exists falls back once to GLM.
    """
    resuming = run.get("resumeGatherer") is True
    prepared = _existing_inputs(run) if resuming else prepare_research(run, bundle, packet=packet)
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
                "parent_handle": run["result"], "name": "🔬 Boom research · " + str(run.get("title") or "program"),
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
                _launch_gatherer, research_agent_choice(run.get("researchAgent")), socket=socket,
                title="Boom research · " + str(run.get("title") or "program"), log_path=prepared["logPath"],
                allocated=allocated, session_known=lambda: recovery.get("sessionId"))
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
