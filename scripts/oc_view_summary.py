"""Standing-account prompts, one shared writer call and immediate Boom display.

The foreground reads Room and verified saved content. Service-owned execution
collects fresh deterministic evidence and uses the unchanged native admission
owners. The live message appendix is never stored as a model conclusion.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

DEFAULT_MODEL = "claude-opus-5-5:high"
PANE = Path(__file__).resolve().parents[1] / "transcription-pane"

SYSTEM = """You write one account of an AI-agent program for Dan, who follows dozens of programs over hours or days.
Give him perspective before the leading edge: what it is for, the meaningful journey, how far the actual plan has
progressed and what substantial work remains, then exactly where it is now. The evidence is source-labelled and
chronological. Registry numbers identify Conductor sessions, not units or a percentage complete. A quick program's
ordered Result legs are its history; a PARTIAL and its resume are the same piece. A full program's leg items are each
worker leg's Result section: the worker's own record of what it did and found, which later audits, decisions and
reports may accept, correct or overrule. A consolidation item is a consolidator's FINAL, the record of a closed chain,
unit or wave built to carry forward what matters in it (for a scope still open, its current PREFIX): the program's own
primary account of that scope, fuller than a Conductor Report. Current messages come in whole rounds: a reply written along the way, beside
a tool call, can hold the substance that the round's short final reply only points to.

Open with two or three plain sentences, then write three recognizable sections in this order: FOR,
THE STORY SO FAR, STATUS. Use readable Markdown headings, short paragraphs, emphasis, bullets or named stages where
helpful. Neither paragraphs nor bullets are required containers. Size the account to relevant developments, not
elapsed time, session count, a fixed word ceiling or bullet quota. Group repetitive handoffs; explain consequential
changes, remediation and their reasons/outcomes.
Name a unit or wave by what it is before relying on its number (for example, unit 2, the gapless proxy handoff).
Hashes and handles can support an actionable statement but are not the statement.

The opening says where the program stands now, whether anything is blocked, and what Dan or the Manager must
decide, or that nothing needs him. Spend detail unevenly: tell the few consequential developments as situations
(what happened or was found, what it changes, what it costs), and group routine work in a sentence, but never hide a
gap among the routine: missing authority or approval, an unchecked claim, a correctness or evidence gap, a risk or
sensitivity nobody has weighed. Give each consequential claim or number with the record it comes from, and a
measured result with what it was compared against. Human-readable and Navigator accounts, and earlier model-written
accounts, are commentary written for Dan: use their framing, never their claims as proof. (The program's own drafts
and deliverables, an email, a document, a slide, are the work itself, not commentary.) When the program delivers to
a place Dan or others read (a dashboard, a release, a shared document, a sent message), say when it last did and
what is finished but not yet there. A program with no such place gets no such line.

FOR starts from the card's Purpose, enriched by SkyView and current Briefs without repeating the purpose three
ways. THE STORY SO FAR explains what was achieved, what changed the approach, the actual plan, important chains
and remaining work. Say early, midway, final review or awaiting a particular step only when evidence supports it.
STATUS covers current work, including unpublished Conductor/primary-worker material, why it stopped, the next
meaningful steps, what Dan or the Manager owes and material uncertainty. Distinguish the stages the work has
actually reached (for code: implemented, tested, reviewed, accepted, activated; for a document or message: drafted,
checked, reviewed, approved, sent); idle or completed labels alone prove none of those.

Newer evidence takes precedence over stale snapshots. Dated card Result/Owed, ConductorState and Ledger status
cells may lag newer reports, decisions, messages and the Ledger's later Curation/dispositions. Carry those later
settlements through: do not resurrect a resolved HALT or an obligation settled by Curation. Source order is not an
authority ranking. Identify a genuine conflict rather than guessing or silently preferring a flattering claim.
Selected windows, deliberate elisions and failed/unread sources are qualified in the evidence. Distinguish
inspected evidence from a record's claim. Cite decisive APs, files or session-message coordinates when useful;
there is no citation-per-paragraph quota. Never invent a plan, handle, acceptance or missing fact.
"""

# A question's rules: no longer the sealed writer's (it writes the standing account only), but pasted verbatim with
# SYSTEM into tool mode's answering brief (oc_view_answer.prepare_answer, [ap:UZA2ED] tweak 1).
FOCUS_SYSTEM = """
The final JSON string is Dan's question or focus. Answer it directly; adapt coverage, length and emphasis while
retaining purpose, material contrary evidence, current obligations and necessary perspective. Even a request for
only the past day retains a very brief earlier trajectory and what led up to that day. The evidence is either the
whole program packet or a selection made for this question. Do not erase the overall journey.
"""

def model_choice(value=None) -> tuple[str, str]:
    """Explicit value or DEFAULT_MODEL parsed through the shared writer grammar (no env override)."""
    text = (value or DEFAULT_MODEL).strip()
    return sealed_choice(text, "medium")


def sealed_choice(value, default_effort):
    """Parse through the shared writer's grammar, independently of an injected generation callable."""
    if str(PANE) not in sys.path:
        sys.path.append(str(PANE))
    from note_writer import parse_choice
    return parse_choice(value, default_effort)


def _writer():
    """The shared one-shot writer."""
    if str(PANE) not in sys.path:
        sys.path.append(str(PANE))
    import note_writer
    return note_writer


# @beacon[
#   id=oc-view-summary@quota_check,
#   slice_labels=opc-boom,opc-claude-seats,
#   kind=ast,
#   comment=Display selected Claude login health from real Room selection and nested account rows as advisory information only; explicit OpenCode skips this read and native admission remains decisive.,
# ]
def quota_check(*, backend=None, room=None) -> tuple[str | None, str]:
    """Display advisory login health without adding another admission decision."""
    if backend == "opencode":
        return None, "OpenCode stateless writer; Claude login health is not used"
    owned = False
    if room is None:
        from engine.room import Room
        room = Room.open()
        owned = True
    try:
        selected = room.login_selection()
        health = room.login_watch_health()
        for verb, answer in (("login_selection", selected), ("login_watch_health", health)):
            if answer.get("ok") is False or answer.get("error"):
                raise RuntimeError(f"Room.{verb} unreadable: {answer.get('error')}")
        label = (selected.get("data") or {}).get("label")
        data = health["data"]
        account = next((row for row in data["accounts"] if row["label"] == label), None)
        status = account["status"] if account else "not known"
        detail = account.get("detail") if account else data.get("detail")
        line = f"🔋 Claude login health ({label or 'not known'}): {status}"
        if detail:
            line += f" ({detail})"
        return None, line
    finally:
        if owned:
            room.store.close()


# Asker labels come from recorded provenance, never from an absent session.
AUTHOR_ASKER = "the program's prompt author"
AGENT_ASKERS = {"prompt_author": AUTHOR_ASKER, "conductor": "a Conductor", "worker": "a worker",
                "lead_seat": "a lead seat", "helper": "a helper", "inbox": "the inbox agent", "session": "an agent"}
def asker_label(asker) -> str:
    """Who asked: 'Dan' only when recorded as Dan/manager/fork; 'not recorded' when absent or unknown."""
    if not asker or not isinstance(asker, dict):
        return "not recorded"
    kind = str(asker.get("kind") or "").strip()
    if not kind or kind in ("unknown", "not_recorded"):
        return "not recorded"
    if kind in ("dan", "manager", "fork"):
        return "Dan"
    if kind == "prompt_author":
        return AUTHOR_ASKER
    name = AGENT_ASKERS.get(kind) or f"an agent ({kind.replace('_', ' ')})"
    own = asker.get("own")
    return name + ("" if own is None else " of this program" if own else " from outside this program")


COVERAGE_EXAMPLES = 5
def coverage_text(coverage) -> str:
    """Counts and the first few omissions; the complete list stays in the run receipt and the account entry."""
    coverage = coverage if isinstance(coverage, dict) else {}
    lines = [f"Status: {coverage.get('status') or 'unknown'}"
             + (" · some sources were trimmed or windowed" if coverage.get("trimmed") else "")]
    for key, label in (("missing", "Unread or missing"), ("omissions", "Deliberately omitted"), ("gaps", "Gaps")):
        values = [value for value in coverage.get(key) or [] if value]
        if not values:
            continue
        lines.append(f"{label}: {len(values)}")
        for value in values[:COVERAGE_EXAMPLES]:
            if isinstance(value, dict):
                where = value.get("handle") or value.get("locator") or value.get("id") or value.get("class") or "?"
                lines.append(f"- {where} · {value.get('class') or value.get('kind') or ''} · {value.get('reason') or ''}".rstrip(" ·"))
            else:
                lines.append(f"- {value}")
        if len(values) > COVERAGE_EXAMPLES:
            lines.append(f"- … and {len(values) - COVERAGE_EXAMPLES} more (the full list is in the run receipt)")
    return "\n".join(lines)


# @beacon[
#   id=oc-view-summary@build_prompt,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Compose one fresh deterministic standing packet with whole orientation, chronological history, current overlays and whole-round current material, followed by honest coverage and time; no prior-base, selected-thread or gathered-material inputs.,
# ]
def build_prompt(bundle: dict, *, card=None, current=None, now=None, state=None) -> str:
    """One source-labelled standing message; soft selection belongs to the collector."""
    from oc_view_story import CARD_PURPOSE_HEAD, CARD_SNAPSHOT_HEAD, card_frame
    carried = "\n".join(str(bundle.get(key) or "") for key in ("orientation", "overlays", "text"))
    missing = (("purpose",) if CARD_PURPOSE_HEAD not in carried else ()) + (
        ("result", "owed") if CARD_SNAPSHOT_HEAD not in carried else ())
    parts = [f"# Program {bundle.get('handle') or bundle.get('program')} · {bundle.get('title') or ''}",
             "## Bundle map\nChronological source evidence; source event clocks are retained. Newer evidence outranks stale snapshots.",
             card_frame(card, missing)]
    if bundle.get("orientation"):
        parts.append(bundle["orientation"])
    if bundle.get("history") or bundle.get("overlays"):
        parts.extend([bundle.get("history") or "", bundle.get("overlays") or ""])
    else:
        parts.append(bundle.get("text") or "(No source body was available; see the coverage notices.)")
    if state:
        parts.append("## Current observed execution (not acceptance)\n" + state)
    material = current if current is not None else bundle.get("current") or bundle.get("currentText")
    if isinstance(material, dict):
        material = material.get("text")
    if material and not (not bundle.get("history") and not bundle.get("overlays") and material in (bundle.get("text") or "")):
        parts.append("## Newest current Conductor / primary-worker material\n" + material)
    parts.append("## Source coverage\n" + coverage_text(bundle.get("coverage")))
    parts.append(f"Now: {now if now is not None else time.time()}")
    return "\n\n".join(str(p) for p in parts if p != "")


def question_head(level, asker, *, dans="Dan's question") -> str:
    """The heading over the question's JSON string: Dan's, as always, or, when an agent asked it ([ap:NO3P6I] §1.5),
    `The question (JSON string), asked by ‹asker_label›`, so no text the boom shows a model calls it Dan's."""
    if asker:
        return f"{level} The question (JSON string), asked by {asker_label(asker)}"
    return f"{level} {dans} (JSON string)"


# @beacon[
#   id=oc-view-summary@summarize_one,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=One unchanged shared-writer call with explicit default-false job intent, exact prompts and truthful returned backend/model evidence; typed WriterError remains visible and requested models never become observed models.,
# ]
def summarize_one(prompt: str, model: str, effort: str, *, attested_job_start=False) -> dict:
    """The standing account's one sealed call on the owner-admitted route, with zero wall-clock deadline."""
    native = _writer()
    writer_err = getattr(native, "WriterError", None)
    try:
        answer = native.write(SYSTEM, prompt, model, effort,
                              **({"attested_job_start": True} if attested_job_start else {}))
    except Exception as error:
        if writer_err is not None and isinstance(error, writer_err):
            code = getattr(error, "detail_code", None) or f"writer_{getattr(error, 'status', 'failed')}"
            return summary_result("unavailable", model=model, effort=effort, error=str(error), error_code=code)
        raise
    text = str(answer.get("text") or "").strip()
    if not text:
        return summary_result("unavailable", model=model, effort=effort,
                              error="The summary writer returned no text", error_code="writer_empty_text")
    route = answer.get("route") if isinstance(answer.get("route"), dict) else {}
    backend = route.get("backend")
    return {"status": "ready", "error": None, "text": text, "seconds": answer.get("seconds"),
            "usage": answer.get("usage"),
            "model": None if route.get("modelEvidence") == "requested" else answer.get("model"),
            "effort": answer.get("effort"), "account": answer.get("account"),
            "requestedModel": model, "requestedEffort": effort,
            "writer_kind": {"claude": "sealed_claude", "opencode": "sealed_opencode"}.get(backend, "none"),
            "route": route or None, "cached": False, "at": time.time()}


def summary_result(status, *, model=None, effort=None, error=None, error_code=None) -> dict:
    """Keep Boom v1's four summary states and unknown/nonready fields; a failure carries its typed error code."""
    result = {"status": status, "text": None, "at": None, "cached": False, "model": model, "effort": effort,
              "seconds": None, "usage": {}, "error": error}
    if error_code is not None:
        result["error_code"] = error_code
    return result


def summary_wire(result: dict | None) -> dict:
    """Project the nine original fields plus optional account/live/common-update metadata; clocks are milliseconds."""
    from oc_view_now import wire_time
    from oc_view_run import update_wire
    result = result or summary_result("disabled")
    ready = result.get("status") == "ready"
    out = {"status": result.get("status") or "unavailable", "text": result.get("text") if ready else None,
           "at": wire_time(result.get("at"), seconds=True) if ready else None,
           "cached": bool(result.get("cached")) if ready else False, "model": result.get("model"),
           "effort": result.get("effort"), "seconds": result.get("seconds"), "usage": result.get("usage") or {},
           "error": result.get("error")}
    for key in ("mode", "coverage", "notes", "build", "kept"):
        if key in result:
            out[key] = result[key]
    if "cache" in result:
        out["cache"] = dict(result["cache"])
    if "live" in result:
        live = dict(result["live"] or {})
        for key in ("asOf", "since"):
            live[key] = wire_time(live.get(key), seconds=True)
        live["messages"] = [{**m, "at": wire_time(m.get("at"), seconds=True)} for m in live.get("messages") or []]
        out["live"] = live
    if "update" in result:
        out["update"] = update_wire(result["update"], json_mode=bool(result.get("_json")))
        source = result.get("update")
        if isinstance(source, dict) and isinstance(out.get("update"), dict):
            for wire_key, names in (
                    ("failedStage", ("failedStage", "failed_stage")),
                    ("errorCode", ("errorCode", "error_code")),
                    ("writerState", ("writerState", "writer_state")),
                    ("publicationState", ("publicationState", "publication_state"))):
                for name in names:
                    if name in source:
                        out["update"][wire_key] = source[name]
                        break
    for key in ("retryEligibility", "retry_eligibility"):
        if result.get(key) is not None:
            out["retryEligibility"] = result[key]
            break
    error_code = result.get("error_code") or result.get("errorCode")
    if error_code is not None:
        out["errorCode"] = error_code
    if isinstance(result.get("answerer"), dict):
        out["answerer"] = result["answerer"]
    return out


def _tokens(usage: dict) -> str:
    total = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return f"{total / 1000:.1f}K in / {(usage.get('output_tokens') or 0) / 1000:.1f}K out"


def _ago(seconds) -> str:
    minutes = int(seconds // 60)
    if minutes < 120:
        return f"{minutes} minutes"
    hours = minutes // 60
    return f"{hours} hours" if hours < 48 else f"{hours // 24} days"


def _tool_header(result: dict) -> list[str]:
    """The actual answerer, partial qualification and saved answer's age."""
    from oc_view_answer import answerer_line
    from oc_view_now import clock
    header = answerer_line(result["answerer"])
    if result["answerer"].get("partialReason"):
        header = "🧰 Partial answer" + header.removeprefix("🧰 Answer")
    if result.get("cached") and result.get("at"):
        header += f" · cached from {clock(result['at'] * 1000)}"
    lines = [header]
    cache = result.get("cache") or {}
    age = cache.get("ageSeconds")
    if cache.get("focusMatched") and isinstance(age, (int, float)) and age > 3600:
        lines.append(f"   Answered {_ago(age)} ago.")
    return lines


def lost_reply_lines(retries, shown=3) -> list[str]:
    """A running build's lost Workflowy replies (its receipt's readRetries, wire clocks), the newest `shown`: each was
    silence until the client's socket timeout, then re-sent; nothing here is acted on."""
    from oc_view_now import clock
    retries = [retry for retry in retries or [] if isinstance(retry, dict)]
    if not retries:
        return []
    lines = [f"   ⚠️ {len(retries)} Workflowy repl{'y' if len(retries) == 1 else 'ies'} lost and re-sent (no answer within "
             "the client's socket timeout); newest last:"]
    for retry in retries[-shown:]:
        lines.append("      " + " · ".join(part for part in (
            " ".join(str(part) for part in (retry.get("call"), retry.get("handle")) if part),
            f"attempt {retry['attempt']}" if retry.get("attempt") else None,
            f"sent {clock(retry['sentAt'])}" if retry.get("sentAt") else None,
            f"lost {clock(retry['lostAt'])}" if retry.get("lostAt") else None) if part))
    return lines


def summary_lines(result: dict) -> list[str]:
    """Readable display with real account provenance, blank lines and a caller-owned socket wait when available.
    A tool answer opens with its 🧰 header, or a confirmed stop notice above any previous answer."""
    from oc_view_now import clock
    from oc_view_run import update_wire
    if result.get("status") == "disabled":
        return []
    update = update_wire(result.get("update"), json_mode=False)
    error = str((update or {}).get("error") or "")
    answer_stopped = False
    if result.get("mode") == "tools" and (update or {}).get("state") == "failed":
        from oc_view_answer import NO_NEW_ANSWER
        answer_stopped = error.startswith(NO_NEW_ANSWER)
    lines = []
    if answer_stopped:
        lines.append(f"⚠️ {error.rstrip('.!?:;')}. Ask the same question with --refresh to try now.")
        if result.get("status") == "ready" and (result.get("cache") or {}).get("focusMatched"):
            lines.append("Showing the previous saved answer.")
    if result.get("status") != "ready":
        label = "skipped" if result.get("status") == "skipped" else "unavailable"
        if not answer_stopped:
            lines.append(f"🧭 Summary {label}: {result.get('error') or 'No account is available yet.'}")
        if (result.get("live") or {}).get("text"):
            lines.extend("   " + line for line in result["live"]["text"].split("\n"))
    else:
        if isinstance(result.get("answerer"), dict):
            lines.extend(_tool_header(result))
        else:
            how = f"cached from {clock(result['at'] * 1000)}" if result.get("cached") and result.get("at") else f"{result.get('seconds')} s"
            lines.append(f"🧭 Summary · {result.get('model')}:{result.get('effort')} on Max · {how} · {_tokens(result.get('usage') or {})}")
        lines.extend("   " + line for line in (result.get("text") or "").split("\n"))
    for row in result.get("kept") or []:  # --keep-under: `🧾 Answer [ap:…] under [ap:S]`, or one ⚠️ line each
        lines.append("   " + row["line"])
    for note in result.get("notes") or []:
        lines.append("   (" + note + ")")
    if update:
        terminal = ("ready", "failed", "cancelled")
        if update.get("state") not in terminal:
            lines.append(f"↻ Account update {update['runId']} · {update['state']}; the account above remains available.")
            lines.extend(lost_reply_lines(update.get("readRetries")))
        elif update.get("state") == "cancelled":
            reason = update.get("error") or "cancelled"
            lines.append(f"   Update cancelled: {reason}.")
        if update.get("error") and not answer_stopped and update.get("state") != "cancelled":
            retry = clock(update["nextAutomaticAt"]) if update.get("nextAutomaticAt") else "not recorded"
            lines.append(f"   Update failed: {update['error']} · next automatic eligibility {retry}; --refresh retries now.")
        if update.get("state") not in terminal:
            lines.append("   Rerun the same view to check readiness (or use --wait); do not add --refresh to checks.")
    return lines


def state_text(row, window) -> str:
    """Reuse the NOW owner's source-qualified execution facts, not another liveness model."""
    from oc_view_now import session_status
    words = {"running": "running", "needs_you": f"stopped and needs Dan ({row.reason})", "finished": f"finished ({row.reason})"}
    text = words.get(row.group, "unknown")
    if row.lead:
        text += f"; its current Conductor is {session_status(window, row.lead['id']) or 'UNKNOWN'}"
    if row.busy:
        text += f"; {len(row.busy)} session(s) busy now"
    if any(v != "ok" for v in window.source_status.values()):
        text += "; source coverage incomplete, counts and group are observed only, unavailable states UNKNOWN"
    return text


# @beacon[
#   id=oc-view-summary@summarize_rows,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Return requested or labelled accounts via oc_view_run.observe with visible error propagation.,
# ]
def summarize_rows(rows, window, *, model=None, records=None, structured=False, hint=None, refresh=False,
                   json_mode=False, wait=False, standalone=False, tools=None,
                   answer_agent=None, collected=None,
                   prompt_author=False, keep_under=None, operation_id=None, programless=False,
                   exclusions=None) -> dict:
    """Delegate per-program Boom account observation to oc_view_run.observe without swallowing failures."""
    from oc_view_cache import effective_hint
    from oc_view_run import observe
    operation = {"operation_id": operation_id, "programless": programless, "exclusions": exclusions}
    model, effort = model_choice(model)
    extra = {}
    if tools or effective_hint(hint) is not None:
        from oc_view_cache import tool_numbers
        extra = {"tools": tools if isinstance(tools, dict) else tool_numbers(tools if tools and tools is not True else None),
                  "answer_agent": answer_agent}
    out = {}
    for row in rows:
        out[row.handle] = observe(row, window, model=model, effort=effort, hint=hint,
                                  mode="tools" if extra else "summary", refresh=refresh,
                                  json_mode=json_mode or wait, standalone=standalone,
                                  **extra,
                                  **({"collected": collected} if collected else {}),
                                  **({"prompt_author": True} if prompt_author and extra else {}),
                                  **({"keep_under": list(keep_under)} if keep_under and extra else {}),
                                  **operation)
    return out if structured else {handle: summary_lines(value) for handle, value in out.items()}
