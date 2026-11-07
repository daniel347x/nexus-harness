"""The boom's LLM program summary (`oc.sh view -v`): purpose and status, optionally focused by `--hint`.

The context of one program is gathered deterministically and read-only:

- its 📇 card (Purpose, Result, Owed) from the local card store;
- its SkyView and current Brief(s), or a quick program's job prompt, from the program root note, all read from the
  Workflowy daemon's node cache (oc_common.cached_note, the read `--records` uses), never a live Workflowy read;
- the full newest assistant messages of its last CONDUCTORS Conductors (the current and previous in full, older ones
  fewer), from OpenCode's database or the Claude transcript;
- every Anchor Point cited in the final messages of its previous CITING Conductors, read once from the node cache
  and labelled with the newest Conductor that cited it.

One model call per program, in parallel, through the Manager App's sealed one-shot Claude Code call on Dan's Max
subscription (transcription-pane/note_writer.write: no API key, no tools, no MCP, no saved session). A summary of
an unchanged context is reused from a local cache, so a repeated `-v` spends nothing. Enabled subscription extra
usage admits paid work past weekly exhaustion; current disabled/exhausted paid entitlement stops it.
Model: --summary-model, else OC_VIEW_SUMMARY_MODEL, else DEFAULT_MODEL
(`model` or `model:effort`). Structured results retain generation time and cache/model/effort/usage provenance;
the established summary text is a projection of those same results, not a second call or cache policy.
An optional hint follows the same capped context, with focus instructions and its own cache identity; without
a hint the original prompt, system and cache key are unchanged.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from oc_client import msg_created, msg_text, msg_type
from oc_running import brief

DEFAULT_MODEL = "claude-opus-5-5:high"
CONDUCTORS = 10              # Conductors whose newest messages are passed
NEWEST_FULL = 5              # newest assistant texts of the current and previous Conductor
NEWEST_OLDER = 3             # of each older one
MESSAGE_BYTES = 8 * 1024     # one message's cap (head kept) for the current and previous Conductor
OLDER_BYTES = 3 * 1024       # for older ones
CITING = 3                   # previous Conductors whose final messages are searched for Anchor Points
NOTE_BYTES = 24 * 1024       # one cached note's cap (head kept)
NOTES_TOTAL = 400 * 1024     # every cached note of one view together
PROMPT_BYTES = 240 * 1024    # one program's deterministic context, before an optional hint
NOTES_SECONDS = 40.0         # the cache-read probe's hard deadline
CALL_SECONDS = 180           # one model call's limit
PARALLEL = 6                 # model calls at once
CACHE = Path.home() / ".local/state/opencode-companion/view-summaries"
PANE = Path(__file__).resolve().parents[1] / "transcription-pane"
AP_RE = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")

SYSTEM = """You write the status summary of one program for Dan, who runs many long-lived AI-agent programs in \
parallel and reads these summaries to remember at a glance what each program is for and exactly where it stands. A \
program is run by a chain of Conductor sessions (each hands off to the next, numbered -001, -002, …); they dispatch \
worker sessions and record work in Workflowy Anchor Points cited as [ap:XXXXXX]. A quick program has one Conductor \
and one lead worker. You are given, in order: the program's 📇 card (Purpose, Result, Owed: short prose its agents \
wrote for exactly this purpose, each stamped with when and by whom), its SkyView (Dan's own framing, often his words \
verbatim) and current Brief or job prompt, the newest assistant messages of its recent Conductors (oldest Conductor \
first, the current one last), and the Anchor Points the previous Conductors cited in their final messages, each \
labelled with the Conductor that cited it.

Write exactly two blocks, in this form and nothing else:

FOR: <what the program is for, in two to four sentences>
STATUS:
- <where it stands, three to seven short lines, each starting with "- ">

FOR: start from the card's Purpose and keep its meaning; tighten it, and enrich it only where the SkyView or Brief \
adds something essential the Purpose lacks. The SkyView and the Purpose often overlap heavily: then follow the \
Purpose and do not restate the SkyView. Say what Dan wants out of the program, not how it is organised.

STATUS: weight recency heavily. The current Conductor's newest messages are the present; earlier Conductors and the \
card's Result are history, useful for what was achieved and what is still pending. Cover what is happening right now \
(or why it stopped), what has been achieved that matters, what is waiting on Dan (a decision, a test, a restart) and \
what the Manager must do, and any open risk. Where the card's Result or Owed is older than the newest messages, \
prefer the messages and say what changed. Use exact handles ([ap:…]), unit names and numbers where they help Dan act; \
never invent one. If the evidence conflicts or is missing, say so in a few words.

Plain, direct prose for a skilled colleague: no preamble, no other headings, no closing remarks, under 250 words."""

FOCUS_SYSTEM = """

For this call, the prompt ends with Dan's summary focus, encoded as a JSON string. It is his question, focus or \
instructions for this summary. Answer it directly from the supplied evidence. You may adapt the FOR/STATUS form \
and length when that better answers him. Still retain the program's purpose, its actual current state, material \
achievements, pending decisions or actions, and open risks; focus must not hide important contrary evidence. \
Distinguish what the evidence establishes from what it does not contain; never invent missing facts or handles. \
This is the same fixed context as an ordinary summary, not an additional investigation."""


def model_choice(value=None) -> tuple[str, str]:
    """(model, effort) from `model` or `model:effort`."""
    text = (value or os.environ.get("OC_VIEW_SUMMARY_MODEL") or DEFAULT_MODEL).strip()
    model, _, effort = text.partition(":")
    return model, effort or "medium"


def _cap(text, limit) -> str:
    data = str(text or "").encode("utf-8")
    if len(data) <= limit:
        return str(text or "")
    return data[:limit].decode("utf-8", "ignore").rstrip() + f"\n… [cut at {limit // 1024} KB of {len(data) // 1024} KB]"


# ----------------------------------------------------------------------------- the cached notes

async def read_notes(programs: dict) -> dict:
    """In the throwaway probe: {handle: {"name", "skyview", "briefs", "job", "cited"}} from the node cache only.

    `programs` maps a program root to the Anchor Points its previous Conductors cited. Each distinct note is read
    once (oc_common.cached_note), capped at NOTE_BYTES, all of them together at NOTES_TOTAL; a note the cache lacks
    is reported as such, never read live."""
    from oc_common import cached_note, quick_policy
    from oc_view import Workflowy, _record_briefs, _record_handle, _record_number, extract_yaml_block
    seen, total, out = {}, 0, {}

    async def note(wf, handle):
        nonlocal total
        if handle in seen:
            return seen[handle]
        if total >= NOTES_TOTAL:
            seen[handle] = {"handle": handle, "error": "skipped: the view's note budget is spent"}
            return seen[handle]
        try:
            name, text = await cached_note(wf, handle)
            text = _cap(text, NOTE_BYTES)
            total += len(text.encode("utf-8"))
            seen[handle] = {"handle": handle, "name": name, "text": text}
        except Exception as error:  # noqa: BLE001 — a note the cache lacks is said, never read live
            seen[handle] = {"handle": handle, "error": f"not in the node cache ({str(error)[:120]})"}
        return seen[handle]

    async with Workflowy(lightweight=True) as wf:
        for root, cited in programs.items():
            entry = {"skyview": None, "briefs": [], "job": None, "cited": {}}
            try:
                name, root_note = await cached_note(wf, root)
                entry["name"] = name
                block = (extract_yaml_block(root_note or "", "program_interface") or {}).get("program_interface") or {}
                seed = block.get("seed") if isinstance(block.get("seed"), dict) else {}
                rows = [r for r in block.get("sessions") or [] if isinstance(r, dict)]
                newest = max(rows, key=_record_number, default={})
                skyview = _record_handle(seed.get("skyview"))
                if skyview:
                    entry["skyview"] = await note(wf, skyview)
                for handle in _record_briefs(newest)[:2]:
                    entry["briefs"].append(await note(wf, handle))
                quick = quick_policy(root_note or "")
                if quick and _record_handle(quick[0].get("job")):
                    entry["job"] = await note(wf, _record_handle(quick[0].get("job")))
            except Exception as error:  # noqa: BLE001
                entry["error"] = f"program root not in the node cache ({str(error)[:120]})"
            for handle in cited:
                entry["cited"][handle] = await note(wf, handle)
            out[root] = entry
    return out


def read_notes_bounded(programs: dict) -> tuple[dict, list[str]]:
    """read_notes in one throwaway process with a hard deadline (MCP cleanup can outlive cancellation)."""
    if not programs:
        return {}, []
    code = ("import asyncio,json,sys; from oc_view_summary import read_notes; "
            "print(json.dumps(asyncio.run(read_notes(json.loads(sys.argv[1])))))")
    try:
        probe = subprocess.run([sys.executable, "-c", code, json.dumps(programs)], cwd=str(Path(__file__).resolve().parent),
                               capture_output=True, text=True, encoding="utf-8", timeout=NOTES_SECONDS, check=True)
        return json.loads(probe.stdout), []
    except Exception as error:  # noqa: BLE001 — summaries still run, on the card and messages alone
        return {}, [f"summary notes unavailable from the node cache ({brief(error, 120)}); summaries use the card and messages"]


# ----------------------------------------------------------------------------- the context of one program

def _texts(sid: str, n: int, cap: int) -> list[tuple[int, str]]:
    """The newest n assistant texts of one session, oldest first, each capped."""
    from oc_view_now import newest_messages
    texts = []
    try:
        for m in newest_messages(sid):
            if msg_text(m).strip():
                texts.append((msg_created(m), _cap(msg_text(m), cap)))
                if len(texts) >= n:
                    break
    except Exception as error:  # noqa: BLE001
        texts = [(0, f"(messages unavailable: {str(error)[:120]})")]
    return list(reversed(texts))


def conductor_context(row) -> list[dict]:
    """The last CONDUCTORS Conductors, oldest first: id, number, newest texts (full), and for each previous one its
    handoff-turn final with the Anchor Points it cites (the program's own root excluded). A quick program, or one
    with a single Conductor, adds its two newest workers with text: there the lead worker carries the substance."""
    from oc_running import metadata
    from oc_view_now import handoff_texts
    e = row.entry
    conductors = list(getattr(e, "conductors", []) or [])
    chain = conductors[-CONDUCTORS:] or ([row.lead] if row.lead else [])
    numbers = getattr(e, "numbers", {}) or {}
    out = []
    for index, s in enumerate(chain):
        recent = index >= len(chain) - 2
        item = {"role": "conductor", "sid": s["id"], "number": numbers.get(s["id"]), "title": s.get("title"),
                "created": (s.get("time") or {}).get("created"), "final": None, "cites": [],
                "texts": _texts(s["id"], NEWEST_FULL if recent else NEWEST_OLDER, MESSAGE_BYTES if recent else OLDER_BYTES)}
        if index < len(chain) - 1:
            successor = chain[index + 1]
            try:
                _, final, _ = handoff_texts(s["id"], (successor.get("time") or {}).get("created"))
                item["final"] = final
                item["cites"] = [h for h in dict.fromkeys(f"[ap:{c.upper()}]" for c in AP_RE.findall(final or ""))
                                 if h != row.handle]
            except Exception:  # noqa: BLE001
                pass
        out.append(item)
    if e is not None and (len(conductors) <= 1 or (row.card or {}).get("kind") == "quick"):
        skip = {s["id"] for s in chain} | {s["id"] for s in getattr(e, "leads", []) or []}
        workers = sorted((s for s in e.members if s["id"] not in skip and metadata(s).get("kind") != "warm"),
                         key=lambda s: -((s.get("time") or {}).get("updated") or 0))
        for s in [w for w in workers if not w.get("parentID") or metadata(w).get("kind") == "seat"][:2]:
            texts = _texts(s["id"], NEWEST_FULL, MESSAGE_BYTES)
            if texts:
                out.append({"role": "worker", "sid": s["id"], "number": None, "title": s.get("title"),
                            "created": (s.get("time") or {}).get("created"), "final": None, "cites": [], "texts": texts})
    return out


def cited_once(chain: list[dict]) -> dict:
    """{handle: [citing Conductor labels, newest first]} over the previous CITING Conductors' finals."""
    previous = [c for c in chain if c["final"] is not None][-CITING:]
    cited = {}
    for c in reversed(previous):
        label = f"Conductor -{c['number']:03d}" if isinstance(c.get("number"), int) else c["sid"]
        for handle in c["cites"]:
            cited.setdefault(handle, []).append(label)
    return cited


def _label(c) -> str:
    return f"Conductor -{c['number']:03d}" if isinstance(c.get("number"), int) else f"Session {c['sid']}"


# @beacon[
#   id=oc-view-summary@build_prompt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One program's deterministic summary context capped at PROMPT_BYTES; an optional ASCII-escaped JSON focus follows intact without displacing context, so even Unicode line separators cannot drop hint text from the Now-filtered cache key.,
# ]
def build_prompt(row, chain: list[dict], notes: dict, state: str, now_text: str, *, hint=None) -> str:
    """Keep ordinary context byte-identical; append a nonempty focus as one escaped JSON line when requested."""
    card = row.card or {}
    parts = [f"# Program {row.handle} · {row.title}", f"Now: {now_text}.", f"Live state: {state}."]
    parts.append("## 📇 Card")
    for key in ("purpose", "result", "owed"):
        part = card.get(key)
        if not part:
            parts.append(f"### {key.title()}: none")
            continue
        stamp = ", ".join(str(x) for x in (part.get("by"), part.get("state"),
                                           time.strftime("%Y-%m-%d %H:%M", time.localtime(part.get("at") or 0))) if x)
        body = "\n".join(f"- {item}" for item in part.get("items") or ["none"]) if key == "owed" else part.get("text") or ""
        parts.append(f"### {key.title()} ({stamp})\n{body}")
    if card.get("resumed_at") and (card.get("result") or {}).get("at", 0) < card["resumed_at"]:
        parts.append("(The program was resumed after this Result was written: the Result is history.)")
    entry = notes.get(row.handle) or {}
    if entry.get("error"):
        parts.append(f"## Program root\n({entry['error']})")
    for title, item in (("SkyView (Dan's framing; it may overlap the Purpose: where it does, prefer the Purpose)",
                         entry.get("skyview")),
                        ("Quick program's job prompt", entry.get("job"))):
        if item:
            parts.append(f"## {title} {item.get('handle')}\n" + (item.get("text") or f"({item.get('error')})"))
    for item in entry.get("briefs") or []:
        parts.append(f"## Current Brief {item.get('handle')} · {item.get('name') or ''}\n"
                     + (item.get("text") or f"({item.get('error')})"))
    conductors = [c for c in chain if c["role"] == "conductor"]
    workers = [c for c in chain if c["role"] == "worker"]
    sections = [("## Conductors, oldest first (the last one is the current Conductor)", conductors),
                ("## The program's newest workers (in a quick program the lead worker does the work; its final "
                 "message is its result)", workers)]
    for heading, items in sections:
        if not items:
            continue
        parts.append(heading)
        for index, c in enumerate(items):
            current = c["role"] == "conductor" and index == len(items) - 1
            when = time.strftime("%m-%d %H:%M", time.localtime((c.get("created") or 0) / 1000))
            who = _label(c) if c["role"] == "conductor" else f"Worker {c['sid']} · {brief(c.get('title'), 120)}"
            parts.append(f"### {who}{' (current)' if current else ''} · created {when} · "
                         f"its newest {len(c['texts'])} assistant messages, oldest first")
            for created, text in c["texts"]:
                parts.append(f"[{time.strftime('%m-%d %H:%M', time.localtime(created / 1000)) if created else '?'}]\n{text}")
            if c.get("final") and not any(text[:300] == c["final"][:300] for _, text in c["texts"]):
                parts.append(f"[final message of its handoff turn]\n{_cap(c['final'], MESSAGE_BYTES)}")
    cited = cited_once(chain)
    if cited:
        parts.append("## Anchor Points cited in the previous Conductors' final messages "
                     "(each once, labelled with the newest Conductor that cited it)")
        for handle, labels in cited.items():
            item = (entry.get("cited") or {}).get(handle) or {"error": "not read"}
            also = f" (also cited by {', '.join(labels[1:])})" if len(labels) > 1 else ""
            parts.append(f"### {handle} · {item.get('name') or ''} · cited by {labels[0]}'s final message{also}\n"
                         + (item.get("text") or f"({item.get('error')})"))
    prompt = _cap("\n\n".join(parts), PROMPT_BYTES)
    if hint and hint.strip():
        prompt += "\n\n## Dan's summary focus (JSON string)\n" + json.dumps(hint, ensure_ascii=True)
    return prompt


# ----------------------------------------------------------------------------- the call

def _writer():
    """The Manager App's sealed one-shot Claude Code call, imported read-only from the pane."""
    if str(PANE) not in sys.path:
        sys.path.append(str(PANE))
    import note_writer
    return note_writer


def quota_check() -> tuple[str | None, str]:
    """Shared subscription extra-usage entitlement, without imposing a seat cap or weekly warning threshold.
    An unreadable quota passes with a plain line; paid overage itself is not a refusal.
    """
    try:
        import oc_backend
        from claude_headless.client import list_all
        host = oc_backend.connect(require_seats=False, wait=False)
        snap = oc_backend.quota_snapshot(list_all(lambda method, **params: host.call(method, wait=False, **params)),
                                         include_extra_usage=True)
        line = oc_backend.quota_line(snap)
    except Exception as error:  # noqa: BLE001 — an unreadable quota never blocks
        return None, f"Max quota unreadable ({brief(error, 80)})"
    if snap.get("extra_usage_covers_limit"):
        return None, line
    if snap.get("using_overage") and snap.get("extra_usage_state") in ("disabled", "exhausted"):
        return "extra usage unavailable (" + str(snap.get("extra_usage_reason")) + "); no summary sent", line
    if snap.get("exhausted"):
        return "the Max quota is exhausted; no summary sent", line
    return None, line


def _cached(key: str):
    try:
        return json.loads((CACHE / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _store(key: str, value: dict) -> None:
    try:
        CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = CACHE / f"{key}.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        for old in sorted(CACHE.glob("*.json"), key=lambda p: p.stat().st_mtime)[:-200]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


# @beacon[
#   id=oc-view-summary@summarize_one,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The sealed summary call retains provenance and the 180-second limit; a nonempty hint adds focus instructions to SYSTEM and the cache identity, while unhinted keys and Now-only reuse stay unchanged and failed or empty answers remain unavailable data.,
# ]
def summarize_one(prompt: str, model: str, effort: str, *, hint=None) -> dict:
    """Return summary provenance with optional focus instructions; preserve ordinary keys and generation clocks."""
    system = SYSTEM + FOCUS_SYSTEM if hint and hint.strip() else SYSTEM
    stable = "\n".join(line for line in prompt.splitlines() if not line.startswith("Now: "))
    key = hashlib.sha256(json.dumps([system, stable, model, effort]).encode("utf-8")).hexdigest()[:32]
    hit = _cached(key)
    if hit and hit.get("text"):
        return {**hit, "status": "ready", "error": None, "cached": True}
    try:
        answer = _writer().write(system, prompt, model, effort, limit=CALL_SECONDS)
    except Exception as error:  # noqa: BLE001 — WriterError or an import failure: the block stays deterministic
        return summary_result("unavailable", model=model, effort=effort, error=brief(error, 200))
    text = str(answer.get("text") or "").strip()
    if not text:
        return summary_result("unavailable", model=model, effort=effort, error="The summary writer returned no text")
    result = {"status": "ready", "error": None, "text": text, "seconds": answer.get("seconds"),
              "usage": answer.get("usage") or {}, "model": answer.get("model") or model,
              "effort": answer.get("effort") or effort, "account": answer.get("account"), "cached": False,
              "at": time.time()}
    _store(key, result)
    return result


def _tokens(usage: dict) -> str:
    fresh = usage.get("input_tokens") or 0
    read = usage.get("cache_read_input_tokens") or 0
    write = usage.get("cache_creation_input_tokens") or 0
    return f"{(fresh + read + write) / 1000:.1f}K in / {(usage.get('output_tokens') or 0) / 1000:.1f}K out"


def summary_result(status, *, model=None, effort=None, error=None) -> dict:
    """A nonready result is explicit data, never a blank successful summary or a fresh generation clock."""
    return {"status": status, "text": None, "at": None, "cached": False, "model": model, "effort": effort,
            "seconds": None, "usage": {}, "error": error}


def summary_wire(result: dict | None) -> dict:
    """The frozen v1 fields; only this projection converts the cache's generation seconds to milliseconds."""
    from oc_view_now import wire_time
    result = result or summary_result("disabled")
    status = result.get("status") or ("unavailable" if result.get("error") else "ready")
    ready = status == "ready"
    return {"status": status, "text": result.get("text") if ready else None,
            "at": wire_time(result.get("at"), seconds=True) if ready else None,
            "cached": bool(result.get("cached")) if ready else False, "model": result.get("model"),
            "effort": result.get("effort"), "seconds": result.get("seconds"), "usage": result.get("usage") or {},
            "error": result.get("error")}


def summary_lines(result: dict) -> list[str]:
    """The existing summary wording, projected from structured provenance (internal clocks remain seconds)."""
    if result.get("status") == "disabled":
        return []
    if result.get("status") == "skipped":
        return [f"🧭 Summary skipped: {result['error']}"]
    if result.get("error") or result.get("status") == "unavailable":
        return [f"🧭 Summary unavailable: {result['error']}"]
    if result.get("cached"):
        from oc_view_now import clock
        how = (f"cached from {clock(result['at'] * 1000)}" if result.get("at") else "cached") + " (context unchanged)"
    else:
        how = f"{result.get('seconds')} s"
    head = (f"🧭 Summary · {result.get('model')}:{result.get('effort')} on Max · {how} · "
            f"{_tokens(result.get('usage') or {})}")
    return ([head] + ["   " + line for line in result["text"].splitlines() if line.strip()]
            + ["   (" + note + ")" for note in result.get("notes") or []])


def state_text(row, window) -> str:
    """The existing row state with truthful backend availability, shared by every summary projection."""
    from oc_view_now import session_status
    busy = [s["id"] for s in row.busy]
    lead = row.lead["id"] if row.lead else None
    words = {"running": "running", "needs_you": f"stopped and needs Dan ({row.reason})", "finished": f"finished ({row.reason})"}
    text = words[row.group]
    if lead:
        text += f"; its current Conductor is {session_status(window, lead) or 'UNKNOWN'}"
    if busy:
        text += f"; {len(busy)} session(s) busy now"
    if any(value != "ok" for value in window.source_status.values()):
        text += "; source coverage incomplete, counts and group are observed only, unavailable states UNKNOWN"
    return text


# @beacon[
#   id=oc-view-summary@summarize_rows,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The single summary owner: quota precedes context and cache lookup, an optional hint follows each program's unchanged deterministic context into separately keyed sealed calls, and structured provenance or the legacy text projection retain the same output contract.,
# ]
def summarize_rows(rows, window, *, model=None, records=None, structured=False, hint=None) -> dict:
    """Return per-program results or legacy text, optionally focused; quota, effort and unhinted caching are unchanged."""
    model, effort = model_choice(model)
    refusal, quota = quota_check()
    window.notes.append(f"summaries: {model}:{effort} on Dan's Max subscription (no per-call charge; weekly quota) · "
                        f"{brief(quota, 140)}; --no-summary skips them")
    if refusal:
        out = {row.handle: summary_result("skipped", model=model, effort=effort, error=refusal) for row in rows}
        return out if structured else {handle: summary_lines(result) for handle, result in out.items()}
    from oc_view_now import EASTERN
    from datetime import datetime
    try:
        chains = {row.handle: conductor_context(row) for row in rows}
        notes, problems = read_notes_bounded({row.handle: list(cited_once(chains[row.handle])) for row in rows})
        now_text = datetime.now(EASTERN).strftime("%Y-%m-%d %H:%M EST")
        prompts = {row.handle: build_prompt(row, chains[row.handle], notes, state_text(row, window), now_text,
                                          hint=hint) for row in rows}
    except Exception as error:  # noqa: BLE001 — summary failure must not discard usable core/card observations
        out = {row.handle: summary_result("unavailable", model=model, effort=effort,
                                        error=f"Summary context unavailable: {brief(error, 160)}") for row in rows}
        return out if structured else {handle: summary_lines(result) for handle, result in out.items()}
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        futures = {pool.submit(summarize_one, prompt, model, effort, hint=hint): handle for handle, prompt in prompts.items()}
        for future in concurrent.futures.as_completed(futures):
            try:
                out[futures[future]] = future.result()
            except Exception as error:  # noqa: BLE001 — one call's failure is per-program data
                out[futures[future]] = summary_result("unavailable", model=model, effort=effort, error=brief(error, 200))
    if problems:
        for handle in out:
            out[handle]["notes"] = [problems[0]]
    return out if structured else {handle: summary_lines(result) for handle, result in out.items()}
