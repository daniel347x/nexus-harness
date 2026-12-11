"""The boom's account writer and immediate display, shared by text and Boom v1.

The foreground reads small local accounts and native recent messages, never a
full program body; its only model call is a question's follow-up selector
(combine_questions, through oc_view_run.follow_up). ``oc_view_run`` owns detached preparation,
research, the shared six-call writer stage and publication. ``oc_view_story``
owns deterministic chronological evidence; ``oc_view_cache`` owns account and
gathering identities and the hourly policy. The sealed pane writer is imported
read-only; it writes the standing account only, since every question is answered
in tool mode (oc_view_answer). Its subscription admission runs only when a generation is needed.

Stored accounts contain model prose only. The last-hour message appendix is
composed for each response, not stored or fed back as a model conclusion.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from oc_running import brief

DEFAULT_MODEL = "claude-opus-5-5:high"
CALL_SECONDS = 180  # The sealed writer's per-call limit up to CALL_SCALE_TOKENS of prompt, not a research deadline.
CALL_SCALE_TOKENS = 200_000  # past it the limit grows with the prompt: size is never a failure
EFFORT_FACTOR = {"xhigh": 3, "max": 5}  # deeper thinking takes longer: a --summary-model at xhigh or max is never stopped for its level
PARALLEL = 6
PANE = Path(__file__).resolve().parents[1] / "transcription-pane"


def call_limit(prompt: str, effort: str | None = None) -> int:
    """Seconds the sealed writer may take: CALL_SECONDS up to CALL_SCALE_TOKENS estimated prompt tokens, proportionally
    more above (about 630 s at the 700K ceiling), so a large gathered selection is never stopped for its size; times
    EFFORT_FACTOR at xhigh (3x) and max (5x), so a deeper level is never stopped for its thinking."""
    from oc_view_cache import opus_tokens
    base = max(CALL_SECONDS, math.ceil(CALL_SECONDS * opus_tokens(prompt) / CALL_SCALE_TOKENS))
    return base * EFFORT_FACTOR.get(str(effort or "").strip().lower(), 1)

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

DELTA = """Here is a prior model-written base account and the evidence selected since it: records new or revised
after the base was written. Merge them into a brand new account. You may rewrite purpose, trajectory, ordering and conclusions where evidence requires it;
do not merely append an update. Preserve still-relevant facts and correct obsolete statements. The prior account
contains no deterministic live-message appendix. Size and format the replacement to the developments and focus."""


def model_choice(value=None) -> tuple[str, str]:
    """Explicit value and environment win over the reversible crunch model and existing default."""
    from claude_crunch import sealed_model
    text = (value or os.environ.get("OC_VIEW_SUMMARY_MODEL") or sealed_model("standing", DEFAULT_MODEL)).strip()
    return sealed_choice(text, "medium")


def sealed_choice(value, default_effort):
    """Parse through the shared writer's grammar, independently of an injected generation callable."""
    if str(PANE) not in sys.path:
        sys.path.append(str(PANE))
    from note_writer import parse_choice
    return parse_choice(value, default_effort)


def _writer():
    """The shared one-shot writer, including its reversible public OpenCode stopgap."""
    if str(PANE) not in sys.path:
        sys.path.append(str(PANE))
    import note_writer
    return note_writer


# @beacon[
#   id=oc-view-summary@quota_check,
#   slice_labels=opc-boom,opc-claude-seats,
#   kind=ast,
#   comment=Admit the captured writer route: OpenCode stateless calls skip Claude quota and account state while Claude keeps its exact annual or monthly check. Tool answering agents retain their unbound precheck and unknown remains distinct from refusal.,
# ]
def quota_check(*, route=None) -> tuple[str | None, str]:
    """Check the bound standing writer, or keep the existing unbound precheck for a tool answering agent."""
    if getattr(route, "backend", None) == "opencode":
        return None, "OpenCode stateless writer; Claude quota is not used"
    annual = route is not None and route.annual is not None
    try:
        import oc_backend
        host = oc_backend.connect(require_seats=False, wait=False)
        rows = oc_backend.quota_rows(host)
        if annual:
            snap = oc_backend._annual_guard_snapshot(rows, route.account, route.binding, None)
            line = oc_backend.quota_line(snap)
            used = (snap["windows"].get("seven_day") or {}).get("utilization")
            seven = oc_backend.load_settings()["claude_quota_seven_day"]
            high_week = isinstance(used, (int, float)) and used >= seven
            if snap["exhausted"] or ((high_week or snap["using_overage"])
                                     and snap["native_overage"]["state"] == "rejected"):
                return "the provider rejected the applicable Max quota; no summary sent", line
            if not snap["extra_usage_covers_limit"]:
                if (high_week or snap["using_overage"]) and snap["extra_usage_state"] in ("disabled", "exhausted"):
                    return "extra usage unavailable; no summary sent", line
                if high_week:
                    return f"Max quota high: seven-day utilization {used:.0%} ≥ {seven:.0%}; no summary sent", line
            return None, line
        captured = {"account": route.account, "credential_binding": route.binding} if route is not None else {}
        snap = oc_backend.quota_snapshot(rows, include_extra_usage=True, **captured)
        if route is None:
            line = oc_backend.quota_line(snap)
        else:
            # The legacy renderer can include unrecognized strings from a native frame or usage response.
            # The bound writer records only fixed statuses and numerical weekly usage from that snapshot.
            window = snap["windows"].get("seven_day") or {}
            used = window.get("utilization")
            weekly = f"weekly {used:.0%}" if type(used) in (int, float) and math.isfinite(used) else "weekly unknown"
            line = f"🔋 Max quota: {weekly} · account {route.account['label']} · stored login"
    except Exception as error:
        return None, "Max quota unreadable" if route is not None else f"Max quota unreadable ({brief(error, 80)})"
    if route is not None and route.monthly_identity is not None and snap.get("exhausted"):
        return "the Max quota is exhausted; no summary sent", line
    if snap.get("extra_usage_covers_limit"):
        return None, line
    if snap.get("using_overage") and snap.get("extra_usage_state") in ("disabled", "exhausted"):
        why = "" if route is not None else " (" + str(snap.get("extra_usage_reason")) + ")"
        return "extra usage unavailable" + why + "; no summary sent", line
    if snap.get("exhausted"):
        return "the Max quota is exhausted; no summary sent", line
    return None, line


# The follow-up combiner reads whole answers on its own model and level (--combiner-model MODEL[:EFFORT]).
TOOL_COMBINER_MODEL = "claude-opus-5-5:xhigh"
EASTERN = ZoneInfo("America/New_York")

# Asker-neutral, and no looser than the bar: B2's sealed re-check measured "… whose answers it needs" (E3's untested
# note 3) attaching a mention-only case in 4 of 9 calls, where this line attached it in 0 of 6 and E3's own in 0 of 6.
COMBINER_SYSTEM = ("You link a new question about one AI-agent program to the earlier questions it repeats or whose "
                   "answers looked into what it asks.\nYou select; you never answer, rewrite or summarize anything.")

# The bar (contract [ap:NO3P6I] §1.7: round 2's Part C [ap:ED8NGJ] with E3's Fix B [ap:KLWN5E]): an earlier answer
# counts when the new question repeats its question or when it looked into what the new question asks; a mere mention
# never counts. The mention sentence matters because the combiner sees only the earlier answers: a fact the new question
# names looks borrowed from the one answer that mentions it ([ap:5AUN6B]: 9 of 10 calls attached one before its
# shared-fact sentence). Part C's own last sentence ("only shares a name, a record or a number") attached on a restated
# finding in 3 of 6 such cases, every call; Fix B got all 18 cases right (36 calls), with no time cost. The selector
# makes two choices (COMBINER_RULES, the text E3 tested); the gatherer choosing with `earlier N` lines makes one
# (COMBINER_BAR). Both are built from the same fragments, so they cannot drift.
_REPEATS = ("the new question repeats or nearly repeats: the same thing asked again, perhaps in other words, at a later "
            "time or with a narrower aim")
_LOOKED_INTO = ("whose answer looked into what the new question asks, or part of it, and so holds something the new "
                "question needs: a finding, a reading of the code or of a session's history, an agent's own answer, a "
                "public reference, a conclusion on the same matter")
_REFERENCES = ('An explicit reference always counts ("that", "it", "the previous question", "following up", "as above", '
               '"the second one"); a bare reference usually means the most recent question it fits.')
_MENTIONS = ("An earlier answer that looked into something else is not related, even when it mentions a name, a record, "
             "a file, a number or a fact that the new question also names or quotes, and even when the new question "
             "seems to have learned that from it: the answering agent can find such a thing again on its own.")

COMBINER_BAR = (f"Attach every earlier question that {_REPEATS}; and every earlier question {_LOOKED_INTO}. "
                f"{_REFERENCES} {_MENTIONS}")

COMBINER_RULES = (
    "Choose two things among the earlier questions.\n\n"
    f"`base`: at most one earlier question that {_REPEATS}, so that its answer brought up to date would answer the new "
    "question. Choose none when the new question asks for something that answer does not set out to cover.\n\n"
    f"`related`: every other earlier question {_LOOKED_INTO}. {_REFERENCES} {_MENTIONS}\n\n"
    'Reply with one JSON object and nothing else: {"base": N or null, "related": [the numbers, oldest first]}, for '
    'example {"base": null, "related": [7]}, {"base": 3, "related": []} or {"base": null, "related": []}.')

# Who asked ([ap:NO3P6I] §1.5; oc_view_cache.agent_asker): shown to the combiner, and to the gatherer choosing with
# `earlier N`, only when an agent's question is among the candidates or is the new one, so a history of Dan's alone
# reads as before. Dan is his Manager, its forks and a caller with no session; every other asker is an agent, named by
# its kind and, where its program is known, as this program's own or from outside.
AUTHOR_ASKER = "the program's prompt author"
AGENT_ASKERS = {"prompt_author": AUTHOR_ASKER, "conductor": "a Conductor", "worker": "a worker",
                "lead_seat": "a lead seat", "helper": "a helper", "inbox": "the inbox agent", "session": "an agent"}
COMBINER_ASKERS = """Each question says who asked it: Dan, or an agent (the program's prompt author, which writes the
complete prompt for the program's next worker and asks to learn what that worker needs; a Conductor, a worker or a
helper; this program's own or from outside it). All are questions about the same program. Who asked decides only a
bare reference: when Dan's own new question refers back without naming what it refers to, it means Dan's most recent
question it fits, not an agent's question asked in between; choose an agent's question only when the new question
plainly refers to it (its words, or what it was about). A question that clearly builds on an agent's question chooses
it, whoever asks; an agent's new question follows the bar as it is."""


def asker_label(asker) -> str:
    """Who asked, as the marks say it: "Dan" for None, else the agent's kind (AGENT_ASKERS; a kind not listed, by its
    name) and, when "own" is known, "of this program" or "from outside this program"; the prompt author is always
    AUTHOR_ASKER."""
    if not asker:
        return "Dan"
    kind = str(asker.get("kind") or "")
    if kind == "prompt_author":
        return AUTHOR_ASKER
    name = AGENT_ASKERS.get(kind) or f"an agent ({kind.replace('_', ' ')})"
    own = asker.get("own")
    return name + ("" if own is None else " of this program" if own else " from outside this program")


def _row_asker(row) -> dict | None:
    """A row's asker: its "asker" (oc_view_cache.earlier_questions, an offered row, a thread row), else a prompt
    author when it carries only the older "promptAuthor" mark (a decision or receipt from before B2), else None (Dan)."""
    asker = row.get("asker")
    if isinstance(asker, dict) and asker.get("kind"):
        return asker
    return {"kind": "prompt_author"} if row.get("promptAuthor") else None

# The answering agent's heading over the attached answers ([ap:ED8NGJ] Part C §2). oc_view_answer.prepare_answer finds
# the thread by its first line and oc_view_research strips it from the gatherer's copy, both through this constant.
THREAD_HEAD = """## Earlier questions about this program
These earlier questions were asked about this program, by Dan or by its own agents, oldest first. Each is attached
with its stored answer verbatim because that answer holds something the new question needs. An earlier answer is a
record of what its agent found at the time it was written: carry forward what still holds, and where the source
evidence above differs, the evidence wins. Answer the new question; do not repeat the earlier answers."""

# What tool mode's gatherer is shown of the earlier questions: all of them on the bypass (elided_block), or the
# ones the combiner did not attach (safety_net_lines). It attaches one with a manifest line `earlier N`, by the
# gatherer's one-choice form of the bar (COMBINER_BAR). No head here may contain THREAD_HEAD's first line.
OFFER_HEAD = """## Earlier questions: yours to choose
The program's most recent earlier questions follow, oldest first and numbered, each with the time it was answered and
its stored answer. Together they are too long for the question selector, so you choose: attach each one the new
question needs, by the bar below, with one manifest line `earlier N` (N its number here), and the answering agent gets
its whole answer; attach none when none fits. An answer over {chars:,} characters shows its first {head:,} and last
{tail:,} characters around the path of its whole text: read that file when your choice turns on the middle. The
answers are earlier model-written accounts, not evidence."""

SAFETY_NET_HEAD = """## Earlier questions the selector did not attach
The question selector chose which of this program's earlier questions the new question needs; the ones it chose reach
the answering agent whole. These are the others, one line each: its number, when it was answered, the question's first
200 characters, the answer's size and the path of its whole text. If what you read shows that the new question needs
one of them after all, by the bar below, attach it with one manifest line `earlier N`, and the answering agent gets its
whole answer."""


def _asked(at) -> str:
    try:
        return datetime.fromtimestamp(at, EASTERN).strftime("%Y-%m-%d %H:%M %Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return "at an unknown time"


def combiner_choice(value=None) -> tuple[str, str]:
    """The selector's existing model owner, using the common sealed grammar and reversible crunch choice."""
    from claude_crunch import sealed_model
    try:
        return sealed_choice(value or sealed_model("selector", TOOL_COMBINER_MODEL), "xhigh")
    except ValueError as error:
        raise ValueError(f"invalid combiner model: {error}") from None


# @beacon[
#   id=oc-view-summary@combine_questions,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Select a base and related earlier questions by number through the shared one-shot writer on the chosen model and effort; preserve whole-answer reading asker labels COMBINER_RULES and the existing structured result without rewriting earlier answers.,
# ]
def combine_questions(hint, candidates, model, *, title=None, effort="xhigh", write=None, author=False,
                      asker=None) -> dict:
    """Which of `candidates` (oc_view_cache.earlier_questions rows, oldest first) the new question needs, as
    {"base": key or None, "related": [keys, oldest first]} (contract [ap:NO3P6I] §1.7).

    The reply is {"base": N | null, "related": [N, …]}: numbers outside the candidates are ignored, a base also listed
    in related counts once (as the base), and the older {"related": […]} reply reads with no base. A reply with
    neither a usable base (a candidate's number) nor a related list raises ValueError.

    Every answer is shown whole, within a limit that grows with the prompt and the level as the writer's does
    (call_limit); `model` and `effort` are the combiner's own (combiner_choice). The real writer
    captures its route only here, with no early standing quota check. Who asks the new question: `asker` (an
    agent's {"kind", "own"?}, oc_view_cache.agent_asker), or `author` (--prompt-author: the program's prompt
    author), else Dan. When it is an agent, or a candidate's row says an agent asked it (its "asker", or the older
    "promptAuthor"), every question is marked with who asked it (asker_label) and COMBINER_ASKERS joins the rules;
    otherwise no question is marked. An earlier question answered with others attached says so (`it was answered
    with N attached`)."""
    numbers = {row["key"]: number for number, row in enumerate(candidates, 1)}
    new = asker if isinstance(asker, dict) and asker.get("kind") else {"kind": "prompt_author"} if author else None
    askers = bool(new) or any(_row_asker(row) for row in candidates)
    program = f"one program{f' ({title})' if title else ''}"
    if askers:
        parts = [f"These are questions about {program}, asked by Dan or by agents. Below are the {len(candidates)} most "
                 "recent earlier questions about it, oldest first, each marked with who asked it, the time it was "
                 "answered and its stored answer, whole; then the new question.", COMBINER_RULES, COMBINER_ASKERS]
    else:
        parts = [f"These are questions about {program}. Below are the {len(candidates)} most recent earlier questions "
                 "about it, oldest first, each with the time it was answered and its stored answer, whole; then the "
                 "new question.", COMBINER_RULES]
    for number, row in enumerate(candidates, 1):
        followed = [str(numbers[key]) for key in ((row["entry"].get("thread") or {}).get("related") or []) if key in numbers]
        answer = str(row["entry"]["account"].get("text") or "")
        parts.append(f"### Earlier question {number} · answered {_asked(row['at'])}"
                     + (f" · asked by {asker_label(_row_asker(row))}" if askers else "")
                     + (f" · it was answered with {', '.join(followed)} attached" if followed else "")
                     + "\nQuestion: " + json.dumps(row["hint"], ensure_ascii=False) + "\nAnswer:\n" + answer)
    parts.append("### New question" + (f" · asked by {asker_label(new)}" if askers else "")
                 + "\n" + json.dumps(hint, ensure_ascii=False))
    prompt = "\n\n".join(parts)
    args = (COMBINER_SYSTEM, prompt, model, effort)
    if write is not None:
        reply = write(*args, limit=call_limit(prompt, effort))
    else:
        native = _writer()
        try:
            reply = native.write(*args, limit=call_limit(prompt, effort))
        except Exception as error:
            if isinstance(error, getattr(native, "WriterError", ())):
                raise
            raise RuntimeError("The question combiner could not complete its sealed call") from None
    chosen = _decode_combiner_reply(reply)
    keys = {number: row["key"] for number, row in enumerate(candidates, 1)}
    usable = lambda n: isinstance(n, int) and not isinstance(n, bool) and n in keys  # noqa: E731
    base, related = chosen.get("base"), chosen.get("related")
    base = base if usable(base) else None
    if base is None and not isinstance(related, list):
        raise ValueError("the selector's reply named neither a base nor a related list")
    picked = {n for n in related if usable(n)} - {base} if isinstance(related, list) else set()
    return {"base": keys[base] if base is not None else None, "related": [keys[n] for n in sorted(picked)]}


def _decode_combiner_reply(reply) -> dict:
    """Typed-first JSON object reader for the question combiner reply (replaces greedy ``\\{.*\\}`` regex).

    Reads ``reply['structured_output']`` directly when present; otherwise parses the JSON reply string strictly with
    ``json.loads`` / ``JSONDecoder.raw_decode`` (flagged fallback until the sealed writer exposes structured output).
    """
    if isinstance(reply, dict) and isinstance(reply.get("structured_output"), dict):
        return reply["structured_output"]
    text = str((reply or {}).get("text") or "").strip() if isinstance(reply, dict) else str(reply or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    decoder = json.JSONDecoder()
    found: dict | None = None
    pos = 0
    while True:
        start = text.find("{", pos)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            pos = start + 1
            continue
        if isinstance(obj, dict) and ("base" in obj or "related" in obj):
            found = obj
        pos = end
    return found or {}


def _earlier_section(number, question, at, text, *, label="verbatim", asker=None) -> str:
    """One earlier question with its answer; `asker` (an agent asked it: {"kind", "own"?}) marks who asked."""
    return (f"### Earlier question {number} · answered {_asked(at)}" + (f" · asked by {asker_label(asker)}" if asker else "")
            + "\nQuestion (JSON string): " + json.dumps(question, ensure_ascii=True) + f"\n\nAnswer ({label}):\n" + text)


# Beside THREAD_HEAD when an attached question is not Dan's (marked with who asked it).
THREAD_ASKERS = "Each was asked by Dan unless it is marked with who asked it."


# @beacon[
#   id=oc-view-summary@thread_block,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The earlier questions a follow-up attaches to its tool-mode build, each with its stored answer verbatim, oldest first, under THREAD_HEAD, never capped (the route budget counts them; past the ceiling C the owner's last step drops the oldest); an agent's question is marked with who asked it (its entry's asker and promptAuthor marker, or its slim record's asker) and THREAD_ASKERS joins the head; an older question whose cache entry was swept is read from its slim record; one in neither is recorded as missing.,
# ]
def thread_block(entries, related, records=None) -> dict:
    """The earlier questions a follow-up was matched to, with their stored answers verbatim, oldest first.

    Nothing is dropped here: the route budget counts them, and the owner's ceiling (_tool_ceiling) drops the oldest
    only as its last step. A key with no stored entry is read from `records` ({key: slim record}: an older question
    the gatherer attached, whose cache entry was swept); one in neither is recorded as missing. `text` is "" when
    nothing is attached; `dropped` is always empty here (the ceiling fills it)."""
    from oc_view_cache import _usable, agent_asker, effective_hint, opus_tokens
    rows, missing = [], []
    for key in related:
        entry, record = entries.get(key), (records or {}).get(key)
        if _usable(entry) and effective_hint(entry.get("hint")) is not None:
            rows.append({"key": key, "hint": effective_hint(entry["hint"]), "at": entry["account"].get("at"),
                         "text": entry["account"]["text"],
                         "asker": agent_asker(entry.get("asker"), prompt_author=bool(entry.get("promptAuthor")))})
        elif isinstance(record, dict) and record.get("answer") and effective_hint(record.get("question")) is not None:
            rows.append({"key": key, "hint": effective_hint(record["question"]), "at": record.get("answeredAt"),
                         "text": record["answer"], "asker": agent_asker(record.get("asker"))})
        else:
            missing.append(key)
    head = [THREAD_HEAD, THREAD_ASKERS] if any(row["asker"] for row in rows) else [THREAD_HEAD]
    text = "\n\n".join([*head, *(_earlier_section(n, row["hint"], row["at"], row["text"], asker=row["asker"])
                                 for n, row in enumerate(rows, 1))]) if rows else ""
    return {"text": text, "related": list(related), "tokens": opus_tokens(text), "missing": missing, "dropped": [],
            "attached": [{"key": row["key"], "hint": row["hint"], "at": row["at"]} for row in rows]}


def elided_block(rows) -> str:
    """The bypass's block for tool mode's gatherer: every offered earlier question (rows {"n", "question", "at",
    "text", "path"}, oldest first, as oc_view_run.offer_thread writes them) with its answer, an answer over
    ELIDE_CHARS shown as its first ELIDE_HEAD and last ELIDE_TAIL characters around one line naming the path of its
    whole text; "" when there are none."""
    from oc_view_cache import ELIDE_CHARS, ELIDE_HEAD, ELIDE_TAIL
    sections = []
    for row in rows:
        text, label = row["text"], "verbatim"
        if len(text) > ELIDE_CHARS:
            text = (text[:ELIDE_HEAD] + f"\n… [{len(text) - ELIDE_HEAD - ELIDE_TAIL:,} characters elided: the whole "
                    f"answer is at {row['path']}] …\n" + text[-ELIDE_TAIL:])
            label = "verbatim, its middle elided"
        sections.append(_earlier_section(row["n"], row["question"], row["at"], text, label=label,
                                         asker=_row_asker(row)))
    if not sections:
        return ""
    askers = [COMBINER_ASKERS] if any(_row_asker(row) for row in rows) else []
    return "\n\n".join([OFFER_HEAD.format(chars=ELIDE_CHARS, head=ELIDE_HEAD, tail=ELIDE_TAIL), COMBINER_BAR, *askers,
                        *sections])


def _net_line(row) -> str:
    """One safety-net line: `earlier N` · when it was answered · the question's first 200 characters · the answer's
    size · the path of its whole text."""
    return (f"- `earlier {row['n']}` · answered {_asked(row['at'])} · "
            + (f"asked by {asker_label(_row_asker(row))} · " if _row_asker(row) else "")
            + json.dumps(row["question"][:200] + ("…" if len(row["question"]) > 200 else ""), ensure_ascii=False)
            + f" · {row['characters'] if isinstance(row.get('characters'), int) else len(row['text']):,} characters"
            + f" · {row['path']}")


def safety_net_lines(rows) -> str:
    """The safety net tool mode's gatherer is shown beside the combiner's choice: SAFETY_NET_HEAD, the bar, then one
    line per earlier question the combiner did not attach (rows as elided_block's): `earlier N` · when it was answered
    · the question's first 200 characters · the answer's size · the path of its whole text; "" when there are none."""
    lines = [_net_line(row) for row in rows]
    askers = [COMBINER_ASKERS] if any(_row_asker(row) for row in rows) else []
    return "\n\n".join([SAFETY_NET_HEAD, COMBINER_BAR, *askers, "\n".join(lines)]) if lines else ""


# The older questions (contract [ap:NO3P6I] §1.6): beyond the newest ten the combiner reads, up to OLDER_QUESTIONS of the
# program's slim records, one line each, for the gatherer alone.
OLDER_HEAD = """## Older questions about this program
The program's older questions, beyond the newest ones the question selector reads, oldest first, one line each: its
number, when it was answered, the question's first 200 characters, the answer's size, the path of its whole text and
its permanent record. Open one when what you read shows the new question may need it; attach it when it meets the bar,
with one manifest line `earlier N`, and the answering agent gets its whole answer."""


def older_lines(rows, *, bar=True) -> str:
    """OLDER_HEAD, the bar unless a block above already carries it (`bar`), then one safety-net line per older slim
    record (rows as safety_net_lines', with "record", its path) ending ` · record ‹path›`; "" when there are none."""
    lines = [_net_line(row) + f" · record {row['record']}" for row in rows]
    askers = [COMBINER_ASKERS] if any(_row_asker(row) for row in rows) else []
    return "\n\n".join([OLDER_HEAD, *([COMBINER_BAR] if bar else []), *askers, "\n".join(lines)]) if lines else ""


COVERAGE_EXAMPLES = 5
# Tool mode: where the gatherer's outside hand-off lands in the answering agent's material (contract [ap:547BDB] §2).
GATHERED_HEAD = "## Gathered for this question"
GATHERED_FIRST_LINE = ("What the gatherer brought from outside the packet for this question: records whole or windowed, "
                       "its own labelled summaries, and the answers it got from the program's agents (each that agent's "
                       "word).")


def coverage_text(coverage) -> str:
    """Counts and the first few omissions; the complete list stays in the run receipt and the account entry."""
    coverage = coverage if isinstance(coverage, dict) else {}
    lines = [f"Status: {coverage.get('status') or 'unknown'}"
             + (" · some sources were trimmed or windowed" if coverage.get("trimmed") else "")]
    if coverage.get("selectedItems") is not None:
        lines.append(f"Selected sources: {coverage.get('selectedItems')} of {coverage.get('candidateItems')} the gatherer listed.")
    for key, label in (("missing", "Unread or missing"), ("omissions", "Deliberately omitted"), ("gaps", "Gaps"),
                       ("ceiling", "Dropped to fit the writer's ceiling")):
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
#   comment=Composes measured chronological sources or the standing account's prior-base delta without head-cropping; the frame first (the packet's orientation, oc_view_story.frame_text: the 📇 card whole, its Result and Owed a dated snapshot, then the SkyView and current Briefs; a card part the bundle carries nowhere is rendered there by the same card renderer, card_frame), then history, overlays and the newest material with a compact coverage section, Now, a follow-up's earlier questions and answers (thread_block) and the exact JSON hint last, headed as Dan's summary focus or, for an agent asker (asker=), as the question that agent asked; in tool mode the gatherer's outside hand-off (gathered=, render_manifest's outsideText) goes after the packet or selection, before the current execution and the newest Conductor messages, under exactly ## Gathered for this question with its fixed first line.,
# ]
def build_prompt(bundle: dict, *, card=None, prior=None, current=None, hint=None, now=None, state=None,
                 thread=None, gathered=None, asker=None) -> str:
    """One long source-labelled user message; selection belongs to the collector, not a final string crop.
    The frame comes first: the bundle's orientation, whose head is the whole card (select_sources' frame_text); a card
    part the bundle carries nowhere (its orientation, overlays or selected text) is rendered there by card_frame.
    `thread` is a follow-up's earlier-questions block, placed just before the question; absent, nothing changes.
    `gathered` (tool mode: the gatherer's outside material, render_manifest's outsideText) goes after the packet or
    selection, under GATHERED_HEAD and its first line; None or blank changes nothing. `asker` (an agent's
    {"kind", "own"?}, oc_view_cache.agent_asker) heads the question as that agent's (question_head); absent, it is
    Dan's summary focus, as always."""
    from oc_view_story import CARD_PURPOSE_HEAD, CARD_SNAPSHOT_HEAD, card_frame
    carried = "\n".join(str(bundle.get(key) or "") for key in ("orientation", "overlays", "text"))
    missing = (("purpose",) if CARD_PURPOSE_HEAD not in carried else ()) + (
        ("result", "owed") if CARD_SNAPSHOT_HEAD not in carried else ())
    parts = [f"# Program {bundle.get('handle') or bundle.get('program')} · {bundle.get('title') or ''}",
             "## Bundle map\nChronological source evidence; source event clocks are retained. Newer evidence outranks stale snapshots.",
             card_frame(card, missing)]
    if bundle.get("orientation"):
        parts.append(bundle["orientation"])
    if prior:
        parts.extend([DELTA, "## Prior model-written base account\n" + str(prior.get("text") or "")])
    if bundle.get("history") or bundle.get("overlays"):
        parts.extend([bundle.get("history") or "", bundle.get("overlays") or ""])
    else:
        parts.append(bundle.get("text") or "(No source body was available; see the coverage notices.)")
    if gathered and str(gathered).strip():
        parts.append(GATHERED_HEAD + "\n" + GATHERED_FIRST_LINE + "\n\n" + str(gathered))
    if state:
        parts.append("## Current observed execution (not acceptance)\n" + state)
    material = current if current is not None else bundle.get("current") or bundle.get("currentText")
    if isinstance(material, dict):
        material = material.get("text")
    if material and not (not bundle.get("history") and not bundle.get("overlays") and material in (bundle.get("text") or "")):
        parts.append("## Newest current Conductor / primary-worker material\n" + material)
    parts.append("## Source coverage\n" + coverage_text(bundle.get("coverage")))
    parts.append(f"Now: {now if now is not None else time.time()}")
    from oc_view_cache import effective_hint
    focus = effective_hint(hint)
    if thread and focus is not None:
        parts.append(thread)
    if focus is not None:
        # Escaping keeps Unicode separators and embedded Now lines inside the value, intact.
        parts.append(question_head("##", asker, dans="Dan's summary focus") + "\n" + json.dumps(focus, ensure_ascii=True))
    return "\n\n".join(str(p) for p in parts if p != "")


# A question's delta ([ap:NO3P6I] §1.8): the head over the earlier answer in the answering seat's material, [ap:ED8NGJ]
# Part C's second heading adapted to one earlier answer and the changes as a file. How to merge is the brief's (E2's
# tested paragraph, oc_view_answer.prepare_answer), so it is not said twice here; the standing account's DELTA is the
# model.
DELTA_HEAD = ("{intro} Below it are the records new or revised since it was written: {changes}. Bring it up to date, "
              "as your brief says: merge, never append. Where the question asks for something that answer does not "
              "cover, look it up; the whole packet is at {packet}.")


# @beacon[
#   id=oc-view-summary@delta_prompt,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=A question's delta material ([ap:NO3P6I] §1.8, E2 [ap:X2YFT0]): the earlier answer verbatim under its heading and DELTA_HEAD (Part C's second heading: the answer these words, or a question this one nearly repeats, were last given; the changes below; the whole packet's path), then the changes' table of contents (packet_toc of changes.md), the changes themselves inline only when small, the other related answers (thread_block), and the question last, headed as Dan's or the asking agent's; no frame inline (the changes file opens with it).,
# ]
def delta_prompt(*, handle, title, answer, delta, toc, changes=None, thread="", hint=None, asker=None) -> str:
    """The answering seat's material for a question's delta, in this order: the earlier answer (under DELTA_HEAD), the
    changes' table of contents, the changes whole when `changes` is given (small), the other earlier answers the
    selector attached (`thread`, under THREAD_HEAD), the question last. `delta` is the run's delta record
    (oc_view_run._delta_generation: baseRun, baseAt, sameWords, baseQuestion, changesPath, changesCharacters,
    changesTokens, changesBlocks, changed, packetPath)."""
    from oc_view_cache import effective_hint
    when = _asked(delta.get("baseAt"))
    if delta.get("sameWords"):
        intro = "This is the answer these same words were last given."
    else:
        words = " ".join(str(delta.get("baseQuestion") or "").split())
        intro = ("This is the answer last given to an earlier question this one nearly repeats, asked in these words: "
                 + json.dumps(words[:400] + ("…" if len(words) > 400 else ""), ensure_ascii=False) + ".")
    if not delta.get("changesBlocks") and delta.get("changed") is False:
        listed = "none: nothing in the program's records changed since it, so answer the new question from it"
    else:
        listed = (f"{delta.get('changesBlocks')} block(s), about {delta.get('changesTokens', 0):,} tokens, whole in "
                  f"`{delta.get('changesPath')}`; their table of contents follows it"
                  + (", then the changes themselves, whole" if changes else ""))
    parts = [f"# Program {handle} · {title}",
             f"## The earlier answer, verbatim (run {delta.get('baseRun')}, written {when})\n"
             + DELTA_HEAD.format(intro=intro, changes=listed, packet=f"`{delta.get('packetPath')}`"),
             str(answer or ""),
             f"## What changed since the earlier answer: the table of contents of `{delta.get('changesPath')}`\n"
             + str(toc or "").rstrip("\n")]
    if changes:
        parts.append(f"## What changed since the earlier answer, whole (`{delta.get('changesPath')}`, inline because "
                     "it is small)\n" + changes.rstrip("\n"))
    if thread:
        parts.append(thread)
    focus = effective_hint(hint)
    if focus is not None:
        parts.append(question_head("##", asker) + "\n" + json.dumps(focus, ensure_ascii=True))
    return "\n\n".join(part for part in parts if part != "")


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
#   comment=One sealed generation of the standing account with the run owner's exact in-memory writer route from early quota admission. The owner controls cache reuse and writer slots; the call keeps its prompt and effort scaled timeout and returns useful text and safe provenance. A failure carries the writer's own typed detail_code (or a safe writer_status/writer_unexpected_error fallback) with zero prose parsing.,
# ]
def summarize_one(prompt: str, model: str, effort: str, *, route=None) -> dict:
    """The standing account's one sealed call on the owner-admitted route, with no prompt-hash reuse."""
    native = _writer()
    try:
        answer = native.write(SYSTEM, prompt, model, effort, limit=call_limit(prompt, effort),
                              **({"route": route} if route is not None else {}))
    except Exception as error:
        if isinstance(error, getattr(native, "WriterError", ())):
            code = getattr(error, "detail_code", None) or f"writer_{getattr(error, 'status', 'failed')}"
            return summary_result("unavailable", model=model, effort=effort, error=str(error), error_code=code)
        return summary_result("unavailable", model=model, effort=effort, error="The summary writer failed",
                              error_code="writer_unexpected_error")
    text = str(answer.get("text") or "").strip()
    if not text:
        return summary_result("unavailable", model=model, effort=effort,
                              error="The summary writer returned no text", error_code="writer_empty_text")
    return {"status": "ready", "error": None, "text": text, "seconds": answer.get("seconds"),
            "usage": answer.get("usage") or {}, "model": answer.get("model") or model,
            "effort": answer.get("effort") or effort, "account": answer.get("account"),
            "route": answer.get("route"), "cached": False, "at": time.time()}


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
        cache = dict(result["cache"])
        for key in ("lastFullAt", "gatheringAt"):
            cache[key] = wire_time(cache.get(key), seconds=True)
        if cache.get("watermark"):
            cache["watermark"] = {**cache["watermark"],
                                  "modifiedAt": wire_time(cache["watermark"].get("modifiedAt"), seconds=True)}
        out["cache"] = cache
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
                    ("gathererState", ("gathererState", "gatherer_state")),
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
    if isinstance(result.get("investigator"), dict):
        out["investigator"] = result["investigator"]
    if isinstance(result.get("answerer"), dict):
        out["answerer"] = result["answerer"]  # a tool answer's answering agent, beside its gatherer ([ap:GMOCN3] §2.4)
    if isinstance(result.get("thread"), dict):
        # A follow-up's account: the earlier questions attached (and any dropped for the cap), oldest first.
        thread = result["thread"]
        out["thread"] = {name: [{"key": row.get("key"), "question": row.get("hint"),
                                 "answeredAt": wire_time(row.get("at"), seconds=True)} for row in thread.get(name) or []]
                         for name in ("attached", "dropped")}
        if isinstance(thread.get("offered"), list):  # tool mode: the candidates shown, and who selected
            out["thread"]["offered"] = [{"n": row.get("n"), "key": row.get("key"), "question": row.get("question"),
                                         "answeredAt": wire_time(row.get("at"), seconds=True),
                                         "characters": row.get("characters")} for row in thread["offered"]]
            out["thread"]["selectedBy"] = thread.get("selectedBy")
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
    """A tool answer's provenance ([ap:GMOCN3] §7.7): the 🧰 answerer line, labelled if partial and dated if cached,
    the gatherer's Investigated by line with its job and asks (a delta has no gatherer: its line names the answer it
    brought up to date and how many records changed since), and once the shown answer is more than an hour old its
    age ([ap:NO3P6I] §1.8: asked again past its hour, it is checked and brought up to date)."""
    from oc_view_answer import answerer_line
    from oc_view_now import clock
    from oc_view_research import investigator_line
    header = answerer_line(result["answerer"])
    if result["answerer"].get("partialReason"):
        header = "🧰 Partial answer" + header.removeprefix("🧰 Answer")
    if result.get("cached") and result.get("at"):
        header += f" · cached from {clock(result['at'] * 1000)}"
    lines = [header]
    info = result.get("investigator") if isinstance(result.get("investigator"), dict) else {}
    investigated = investigator_line(info)
    if investigated:
        job = {"outside": "gathered outside the packet",
               "select": "selected from the packet and gathered outside it"}.get(info.get("job"))
        asks = info.get("asks")
        lines.append("   " + investigated + (f" · {job}" if job else "")
                     + (f" · {asks} ask{'' if asks == 1 else 's'}" if isinstance(asks, int) else ""))
    build = result.get("build") if isinstance(result.get("build"), dict) else {}
    if build.get("kind") == "delta":
        base, delta = build.get("base") or {}, build.get("delta") or {}
        count = delta.get("changesBlocks")
        lines.append(f"   ↻ A delta: the answer of {_asked(base.get('at'))}"
                     + (f" (run {base['record']})" if base.get("record") else "") + " brought up to date"
                     + (f" from {count} record{'' if count == 1 else 's'} new or revised since it" if isinstance(count, int)
                        else "") + "; no gatherer")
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
            from oc_view_research import investigator_line
            investigated = investigator_line(result.get("investigator"))
            if investigated:
                lines.append("   " + investigated)
        attached = (result.get("thread") or {}).get("attached") or []
        if attached:
            dropped = len((result.get("thread") or {}).get("dropped") or [])
            lines.append(f"   ↳ A follow-up, built with {len(attached)} earlier question(s) and their answers: "
                         + "; ".join(json.dumps(brief(row.get("hint") or "", 100), ensure_ascii=False) for row in attached)
                         + (f" ({dropped} older dropped for size)" if dropped else ""))
        lines.extend("   " + line for line in (result.get("text") or "").split("\n"))
    for row in result.get("kept") or []:  # --keep-under: `🧾 Answer [ap:…] under [ap:S]`, or one ⚠️ line each
        lines.append("   " + row["line"])
    for note in result.get("notes") or []:
        lines.append("   (" + note + ")")
    if update:
        if update.get("state") not in ("ready", "failed"):
            lines.append(f"↻ Account update {update['runId']} · {update['state']}; the account above remains available.")
            lines.extend(lost_reply_lines(update.get("readRetries")))
        if update.get("error") and not answer_stopped:
            retry = clock(update["nextAutomaticAt"]) if update.get("nextAutomaticAt") else "unknown"
            lines.append(f"   Update failed: {update['error']} · next automatic eligibility {retry}; --refresh retries now.")
        doorbell = update.get("doorbell")
        if doorbell and update.get("state") not in ("ready", "failed"):
            import oc_doorbell
            bg = oc_doorbell.background_how(oc_doorbell.nearest_runtime(os.environ))
            lines.append(f"🛎️ To be notified, arm `oc.sh seat wait --socket \"{doorbell['target']}\" --max 3000` {bg}. "
                         "Exit 2: re-arm; then rerun this view without --refresh. This descriptor is not an armed wait.")
        elif update.get("state") not in ("ready", "failed"):
            lines.append("   Rerun the same view to poll local readiness; do not add --refresh to polls.")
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
#   comment=Return requested or labelled fallback accounts and native messages before admission or gathering; eligible replacements share the detached owner. Pass raw gatherer and answerer requests so only the owner reads posture and resolves ladders. Preserve question size helper rule models collected receipts prompt-author and keep-under; a waiting caller attaches no marker AP. A durable operation_id reaches observe only when that seam accepts it, and a pre-cutover BoomNotMigrated refusal is re-raised rather than reported as an unavailable account.,
# ]
def summarize_rows(rows, window, *, model=None, records=None, structured=False, hint=None, refresh=False,
                   json_mode=False, research_agent=None, wait=False, standalone=False, no_chinese=False, tools=None,
                   answer_agent=None, helper_agent=None, check_model=None, combiner_model=None, collected=None,
                   prompt_author=False, keep_under=None, operation_id=None) -> dict:
    """No full source reads, prepared files, gatherer or account writer runs on this foreground path (a question's
    small follow-up selector call is the one exception: oc_view_run.follow_up).
    `collected` carries standing receipts that the caller has already waited on. `prompt_author` (--prompt-author)
    and `keep_under` (--keep-under: the answer node's targets) reach observe only when set, so every other call is
    as it was.

    A question (a nonblank `hint`) is always asked in tool mode ([ap:GMOCN3] §2.1, §10; [ap:UZA2ED] §4): `tools`
    (--tools: oc_view_cache.tool_numbers' dict, or a size it reads) sets its size, the default size when absent;
    raw gatherer and answering-agent requests pass to the owner, which resolves both ladders once before spending.
    The helper agent (helper_agent_choice) keeps its no-Chinese rule here.
    `check_model` and `combiner_model` (MODEL:EFFORT, validated by the caller) ride on the run as
    given. With no question every call is the standing account's on the sealed writer, unchanged.
    `operation_id` is the CLI's durable --operation-id: it reaches `observe` only when that seam accepts it
    (P4b adds it), so pre-cutover callers keep working unchanged."""
    from oc_view_cache import effective_hint
    from oc_view_run import observe
    from oc_view_research import helper_agent_choice, no_chinese_requested
    from engine.prog.boom import BoomNotMigrated
    import inspect
    operation = {}
    if operation_id is not None and "operation_id" in inspect.signature(observe).parameters:
        operation["operation_id"] = operation_id
    model, effort = model_choice(model)
    no_chinese = no_chinese_requested(no_chinese)
    extra = {}
    if tools or effective_hint(hint) is not None:
        from oc_view_cache import tool_numbers
        extra = {"tools": tools if isinstance(tools, dict) else tool_numbers(tools if tools and tools is not True else None),
                 "answer_agent": answer_agent,
                 "helper_agent": helper_agent_choice(helper_agent, no_chinese=no_chinese),
                 "check_model": check_model, "combiner_model": combiner_model}
    out = {}
    for row in rows:
        try:
            # A caller that waits in this call polls the local receipt: no marker AP.
            out[row.handle] = observe(row, window, model=model, effort=effort, hint=hint,
                                      mode="tools" if extra else "summary", refresh=refresh,
                                      json_mode=json_mode or wait, research_agent=research_agent, standalone=standalone,
                                      no_chinese=no_chinese, **extra,
                                      **({"collected": collected} if collected else {}),
                                      **({"prompt_author": True} if prompt_author and extra else {}),
                                      **({"keep_under": list(keep_under)} if keep_under and extra else {}),
                                      **operation)
        except BoomNotMigrated:
            raise
        except Exception as error:
            out[row.handle] = summary_result("unavailable", model=model, effort=effort,
                                             error=f"Account cache unavailable: {brief(error, 220)}")
    return out if structured else {handle: summary_lines(value) for handle, value in out.items()}
