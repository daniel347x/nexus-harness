"""Boom's file-backed answering agent, routed strictly through Room and declared model windows.

Reads seat provenance strictly from Room.session(S), dispatches conversation reads by
Room.session(S).engine and transcript_path (never id prefixes), reads the started model's
context window from allocator_providers.model_entry(model) (failing closed with
model_window_not_declared when absent), and lets a written deliverable succeed on its own
when conversation history is copy unavailable (timing, message_count, tool_count = 'not known').
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import re
import shlex
import time
from pathlib import Path
from typing import Any

import oc_seat as seat
import oc_view_research as research
from oc_client import msg_tokens, msg_tools, msg_type
from oc_running import brief as _brief

DEFAULT_ANSWER_AGENT = "quick-opus55-xhigh"
LAUNCHER, DEFAULT_ROW = "oc_view.answer", "MGR_TOOL.boom"
CLAUSES = ("[ap:SIICV9]", "[ap:70F9IK]", "[ap:FUQ5BQ]")
CLAUSES_LINE = "You only read: their rules about changing code, beacons and dispatch fields do not apply to you."
NO_NEW_ANSWER = "No new answer: "
GATHERED_HEAD = "## Gathered for this question"
CURRENT_HEAD = "## Newest current Conductor / primary-worker material"
DAN_ON_ASKING = (
    '"whatever the worker is in the program that actually has in its context the actual using of the '
    'tools, the actual reading of the material ... they have developed a *semantic universe* that is '
    "maybe different from the semantic universe of all of the material that's been now sent to be "
    'available even to the gatherer. Why not allow that to be taken advantage of? ... How do you gain '
    'access to that semantic universe? Well, why not ask those things a question? Just ask them. Let them '
    'take advantage of the context they have to do your work for you for free. It minimizes the tool '
    'calls."'
)
_ASK_CALL = re.compile(
    r"(?:^|[\n;&|(]|\b(?:bash|sh|python3?)\s)\s*[\"']?[^\s\"';&|()]*"
    r"(?:oc\.sh[\"']?\s+ask\b|oc_ask\.py\b)"
)
_SHELL_OPERATOR = re.compile(r"[|&;<>]")
SHELL_TOOLS = {"bash", "shell", "run_command"}
_HANDLE = re.compile(r"\[ap:[A-Za-z0-9]+\]")


class AnswerError(RuntimeError):
    """A readable failure of the answering seat: the build fails with this one line."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code


class CopyUnavailableError(AnswerError):
    """Raised when a seat's conversation copy is absent (missing transcript_path or unreadable copy)."""


# @beacon[
#   id=oc-view-answer@answer_agent_choice,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Select the answering agent strictly via oc_view_research.choose_boom_seat(..., program=P) with no env overrides.,
# ]
def answer_agent_choice(requested=None, *, program: str | None = None, room: Any = None) -> str:
    """Resolve the answering agent through oc_seat_posture.choose_seat(..., program=P)."""
    pick = research.choose_boom_seat("answerer", program=program, agent=requested, room=room)
    return pick.agent or DEFAULT_ANSWER_AGENT


def answer_launch(agent: str) -> dict:
    """{agent, model, effort, backend} from agent metadata."""
    pins = research.research_launch(agent)
    model, effort = pins["model"].partition("#")[0], pins["variant"]
    backend = seat.seat_backend(agent, None)
    return {
        "agent": agent,
        "model": model.split("/", 1)[1] if backend == "claude" and "/" in model else model,
        "effort": effort,
        "backend": backend,
    }


# @beacon[
#   id=oc-view-answer@model_window,
#   slice_labels=opc-boom,opc-allocator,
#   kind=ast,
#   comment=Read the started model's declared integer context window from allocator_providers.model_entry(model); fails closed with model_window_not_declared when absent (no 1M fallback).,
# ]
def model_window(model: str, *, catalog_path: str | Path | None = None) -> int:
    """Read the declared positive integer context window from allocator_providers.model_entry(model)."""
    import allocator_providers

    bare = str(model or "").strip().partition("#")[0]
    if not bare:
        raise AnswerError("model_window_not_declared: empty model id", code="model_window_not_declared")
    entry = allocator_providers.model_entry(bare, path=catalog_path)
    if entry is None and "/" in bare:
        entry = allocator_providers.model_entry(bare.split("/", 1)[1], path=catalog_path)
    window = entry.get("window") if isinstance(entry, dict) else None
    if type(window) is int and window > 0:
        return window
    raise AnswerError(
        f"model_window_not_declared: allocator_providers.model_entry({bare!r}) declares no integer window",
        code="model_window_not_declared",
    )


def seat_target(window: int, ceiling: int) -> float:
    """The answering seat's context target from a declared positive integer window (fails closed if undeclared)."""
    from oc_view_cache import ANSWER_ROOM_TOKENS

    if type(window) is not int or window <= 0:
        raise AnswerError(
            "model_window_not_declared: seat_target requires a declared positive integer window",
            code="model_window_not_declared",
        )
    return min(1.0, (ceiling + ANSWER_ROOM_TOKENS) / window)


async def read_clauses(wf) -> list[tuple[str, str]]:
    """The three worker clauses, read live once for this build: [(handle, text)]; an unreadable one keeps a line
    saying so, so the agent can read it itself (a missing clause never fails an answer)."""
    out = []
    for handle in CLAUSES:
        reason = "an empty reply"
        try:
            text = str(await wf.call("node", "read", {"node_handle": handle, "max_lines": 0}) or "")
            text = text.removeprefix("[name: not editable] ").strip()
        except Exception as error:  # noqa: BLE001 - guidance only: the answer can go on without it
            text, reason = "", _brief(str(error) or type(error).__name__, 160)
        out.append((handle, text or f"{handle} could not be read now ({reason}); read it yourself with node.read "
                                    "if you need it."))
    return out


def _quoted(target: str) -> str:
    return f'"{target}"' if _HANDLE.fullmatch(target) else shlex.quote(target)


def waiting_seats(run: dict) -> list[dict]:
    """The sessions waiting on this run's answer that the boom's agents could otherwise ask, or have paused: the run's
    caller (callerSession, from its own environment) and every caller that joined it (oc_view_run._join), each when
    it is the program's prompt author (--prompt-author) or one of the program's own sessions (the request row's
    members and Conductors). [{"session", "promptAuthor"}], the caller first, each once; a prompt author whose
    session could not be read is {"session": None, "promptAuthor": True}. A caller outside the program (a Manager,
    the App, a terminal) is not within the agents' reach, so it is not named and their briefs are as they were."""
    row = run.get("row") if isinstance(run.get("row"), dict) else {}
    program = {str(member.get("id")) for name in ("members", "conductors") for member in row.get(name) or []
               if isinstance(member, dict) and member.get("id")}
    callers = [{"session": run.get("callerSession"), "promptAuthor": bool(run.get("promptAuthor"))},
               *(caller for caller in run.get("joined") or [] if isinstance(caller, dict))]
    seats, seen = [], {}
    for caller in callers:
        session, author = str(caller.get("session") or "") or None, bool(caller.get("promptAuthor"))
        if not (author or (session and session in program)):
            continue
        if session in seen:
            seen[session]["promptAuthor"] = seen[session]["promptAuthor"] or author
            continue
        seen[session] = {"session": session, "promptAuthor": author}
        seats.append(seen[session])
    return seats


def _seat_name(seat: dict) -> str:
    if not seat["session"]:
        return ("the program's prompt author, whose session id could not be read (never ask, or have paused, a session "
                "you take to be this program's prompt author)")
    kind = "the program's prompt author" if seat["promptAuthor"] else "one of the program's own sessions"
    return f"`{seat['session']}` ({kind})"


def run_asker(run: dict) -> dict | None:
    """Who asked this run's question when it was an agent ({"kind", "own"?}, oc_view_cache.agent_asker on run["asker"],
    resolved before the briefs), else None (Dan's). A prompt author's question Dan joined (humanJoined) is his."""
    from oc_view_cache import agent_asker
    return agent_asker(run.get("asker"), prompt_author=bool(run.get("promptAuthor")) and not run.get("humanJoined"))


def waiting_paragraph(run: dict) -> str:
    """K2's paragraph for the gatherer's and the answering agent's briefs: who asked and is waiting within reach
    (waiting_seats), never to be asked or paused, and asking every other agent still open. A question the program's
    prompt author asked (and Dan did not join) adds what that author is and does with the answer; a question any
    other agent asked (run["asker"], oc_view_cache.agent_asker: not Dan's Manager, a fork or a terminal) says which
    agent, so "Dan's question" in the brief means this one, under **Who asked.** when no one waits within reach.
    "" for Dan's own question with no one waiting within reach. Prompt-only: nothing in `oc.sh ask` or `oc.sh steer`
    refuses a boom seat's ask or a Conductor's pause of it."""
    from oc_view_summary import asker_label
    seats = waiting_seats(run)
    text = ""
    if seats:
        names = [_seat_name(seat) for seat in seats]
        who = names[0] if len(names) == 1 else "; ".join(names[:-1]) + "; and " + names[-1]
        one = len(seats) == 1
        text = (f"**Who is waiting on this answer.** {who} asked this question and {'is' if one else 'are'} waiting on "
                f"your answer. Never ask {'it' if one else 'them'} (`oc.sh ask`), and never ask anyone, the Conductor "
                f"included, to pause {'it' if one else 'them'} or to ask {'it' if one else 'them'} for you: no chained "
                f"ask names {'it' if one else 'them'}. This holds over every line about asking here, \"the Conductor "
                "first\" included. Ask the program's other agents as usual.")
    author = bool(run.get("promptAuthor")) and not run.get("humanJoined")
    asker = run_asker(run)
    if author and text:
        text += (" This question is the prompt author's: it writes the complete prompt for the program's next worker "
                 "from your answer. Where this brief says Dan's question, it means this one; answer it as fully as you "
                 "would answer Dan, since it stays in the program's question history beside his.")
    elif asker and asker["kind"] != "prompt_author":
        said = (f"This question was asked by {asker_label(asker)}, not by Dan: where this brief says Dan's question, it "
                "means this one; answer it as fully as you would answer Dan, since it stays in the program's question "
                "history beside his.")
        text = f"{text} {said}" if text else f"**Who asked.** {said}"
    return text


def chained_ask_request(role: str, *, launcher: str, target: str, waiting=()) -> str:
    """Appendix C.2 of the specification: a boom agent's request that the Conductor pause a running agent, ask it and
    resume it, in its own foreground; `role` is "gatherer" or "answering agent". ‹id›, its row and title, why it is
    best placed and the question are the asking agent's to fill in. The resume steer carries --force, which C.2's
    text lacks: after the pause and the ask the agent is idle, and a steer to an idle worker is refused without it.
    `waiting` (the session ids waiting_seats names) adds one line telling the Conductor to decline a pause of any of
    them, a second guard beside the brief's own."""
    program = _quoted(target)
    held = [str(session) for session in waiting if session]
    many = len(held) > 1
    guard = (f"> {', '.join(held)} asked this question and {'are' if many else 'is'} waiting on its answer: if ‹id› is "
             f"{'one of them' if many else 'that session'}, decline, and never pause it.")
    return "\n".join([
        f"> I am the boom's {role} for a question about this program; I only read. I would like to ask ‹id› (‹its "
        "row and title›), which is running, the question below, because ‹why it is best placed›. Is it all right to "
        "pause it and ask? You decide.",
        *([">", guard] if held else []),
        ">",
        f"> If yes, in your foreground: pause it with `bash {launcher} steer {program} --sid ‹id› --rules --file -` "
        "saying *Pause: finish the tool call in hand, then end your turn with one line saying where you stopped; a "
        f"question comes next, then the word to continue*; wait for it, `bash {launcher} seat wait ‹id› --max 540`; "
        f"ask it, `bash {launcher} ask ‹id› --max 540 --check-answer` with the question in a heredoc; resume it with "
        f"`bash {launcher} steer {program} --sid ‹id› --rules --force --file -` saying *Continue your task exactly "
        "where you stopped*, and re-arm your own background wait on it as usual. Then reply here with its answer "
        "verbatim, labelled as its words, and add anything you know.",
        ">",
        "> If not: say why, and answer what you can yourself.",
        ">",
        "> The question: ‹…›"])


def _delta_parts(run: dict, title: str, target: str, prompt: str) -> dict:
    """A delta's four paragraphs of the answering brief (E2's tested brief [ap:10RGBW], [ap:NO3P6I] §1.8): the opening
    "as an update", the material and its two files, the Work lead (with E2's added line: run again what a change
    touches) and the merge paragraph, plus its line on the Q&As already asked. `run["delta"]` is
    oc_view_run._delta_generation's record."""
    from oc_view_cache import utc_minute
    from oc_view_summary import THREAD_HEAD, _asked
    delta = run["delta"]
    same, changed = bool(delta.get("sameWords")), delta.get("changed") is not False
    what = ("the boom answered these same words before" if same else
            "the boom answered a question this one nearly repeats before, and that answer is your starting point")
    what += (", and the program's records have changed since" if changed else
             "; nothing in the program's records has changed since")
    opening = (f"You are a QUICK WORKER answering one question about one program for the boom, with tools, **as an "
               f"update**: {what}. Program: {title} ({target}). Run {run.get('runId')}; the earlier answer: run "
               f"{delta.get('baseRun')}. This is a question, not a task: research, then write the answer file.")
    held = ["the earlier answer whole and verbatim", "the table of contents of what changed since it"]
    if delta.get("inline"):
        held.append("the changes themselves, whole (they are small)")
    if THREAD_HEAD.splitlines()[0] in prompt:
        held.append("the earlier questions whose answers this one needs, whole")
    gathered, at = delta.get("gatheredAt"), delta.get("baseAt")
    since = (time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(float(gathered))) if isinstance(gathered, (int, float))
             else "the earlier answer's time")
    material = (
        "**Your material is already in this message**, below `# The material`: " + ", ".join(held) + "; and Dan's "
        "question, last. Two files hold the rest" + ("; the first is also inline" if delta.get("inline") else
                                                     "; they are not in this message") + ":\n"
        f"- **What changed since the earlier answer:** `{delta.get('changesPath')}` ({delta.get('changesCharacters', 0):,} "
        f"characters, about {delta.get('changesTokens', 0):,} tokens by the boom's estimate): every program record new "
        "or revised since the earlier answer's cut, whole, in history order, each under its `### C‹nnnn› · class · "
        "handle · title` heading; the table of contents lists them with their lines and sizes. The boom's own change "
        "finder compares each record's name and text with the cut, so a record only moved is not in it. The file opens "
        "with the orientation (the card, and the SkyView, the current Briefs or a quick assignment where they changed).\n"
        f"- **The whole program as it stands now:** `{delta.get('packetPath')}` ({delta.get('packetCharacters', 0):,} "
        "characters), the packet a full build would read, for anything the earlier answer did not cover.\n"
        "Search either file with `rg -n` before reaching for Workflowy, and read a block whole once it bears on the "
        "question.\n"
        f"- **When:** the earlier answer's records were gathered at about {utc_minute(gathered)} ({_asked(gathered)}) "
        f"and the answer was written at {utc_minute(at)} ({_asked(at)}). **Code is not in the records:** what the "
        "earlier answer says about code it read then; in the repository it names, `git log --since=" + since
        + " -- ‹paths›` and `git diff ‹commit› main -- ‹path›` show what changed since.")
    work = ("**Work.** Start from the earlier answer and the table of contents. Read whole the changed records that bear "
            "on the question (`rg -n` the changes file for its terms, then open each block that hits at its heading); a "
            "change that does not bear on the question needs no reading. For each thing the earlier answer says, ask "
            "whether a change touches it: the code it quoted, the state it reported (running, uncommitted, not on "
            "`main`), the decisions it left to Dan. Where the earlier answer ran or tested something and a change "
            "touches it, run it again on today's code. Look something up only when the answer turns on it: a record the "
            "material cites, a term it does not define, what the code does now, what a session said. Stop when the next "
            "lookup would not change the answer.")
    asked = ("The Q&As in the changes file and those the earlier answer cites were already asked: never re-ask those.")
    merge = ("**Bring the answer up to date: merge, never append.** Write one answer to the question as things stand "
             "now: the earlier answer brought up to date" + ("" if same else " and turned to this question's aim")
             + ", not the earlier answer followed by an update. Keep what still holds, where it is; correct what "
             "changed, where it is said; remove what is no longer true; add what is new where it belongs; and when the "
             "change is large enough that the old shape no longer fits, reshape it. Where a change contradicts the "
             "earlier answer, the change wins: the earlier answer is a model-written account, not evidence. Label any "
             "claim of the earlier answer you carry over without re-checking when its source may have changed. Keep "
             "the update about the earlier answer's size; the history goes in a sentence where the current state is "
             f"what the question needs. End with `## What changed since the earlier answer ({_asked(at)})`: one line "
             "for each thing this update changed, with the record or commit that changed it.")
    return {"opening": opening, "material": material, "work": work, "asked": asked, "merge": merge}


# @beacon[
#   id=oc-view-answer@prepare_answer,
#   slice_labels=opc-boom,opc-addressing,
#   kind=ast,
#   comment=Prepare the answering brief clauses and material with the question last, resolving scripts/oc.sh canonically via published_source.stable_entry. Dan receives answer.md, not chat; unchecked.md marks important unchecked work and is shown verbatim. Preserve the writer's rules asking and read-only scope, and the delta's merge-never-append brief. Each fallback has its own output directory.,
# ]
def prepare_answer(run: dict, prompt: str, *, clauses) -> dict:
    """→ {"brief", "attachment", "paths"}. `prompt` is build_prompt's output for this build (the question last), or
    a delta's material (oc_view_summary.delta_prompt) when `run["delta"]` names one; `clauses` the [(handle, text)]
    read_clauses returns. The brief is the socket's note and the head of the first message; the attachment adds the
    clauses and the material. Both are written to the run's scratch."""
    from oc_view_cache import opus_tokens
    from oc_view_summary import FOCUS_SYSTEM, SYSTEM, THREAD_HEAD
    from published_source import stable_entry
    scratch = Path(str(run.get("answerScratch") or run["scratch"]))
    if not scratch.is_absolute():
        raise AnswerError(f"The answer scratch must be an absolute host-readable directory, not {scratch}.")
    scratch.mkdir(parents=True, exist_ok=True)
    answer_path, unchecked_path = scratch / "answer.md", scratch / "unchecked.md"
    target = str(run.get("target") or run.get("program"))
    title = str(run.get("title") or target)
    launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
    gathered = run.get("route") == "gathered"
    exclusions = tuple(run.get("exclusions") or ())
    check = f" --check-model {shlex.quote(str(run['checkModel']))}" if run.get("checkModel") else ""
    ask_flags = f"--max 540 --when-idle 300 --check-answer{check}"

    held = [("a selection the gatherer made for this question" if gathered else
             "the program's whole deterministic packet") + f" (about {opus_tokens(prompt):,} tokens)",
            "the orientation frame (the card whole, its Result and Owed a dated snapshot; the SkyView and the current "
            "Briefs; then the references block: every Anchor Point, Dock, slice group, parcel and file path the "
            "program's StageConfiguration or `policy:` block names, and each DECISION that brings in a reference the "
            "packet neither carries nor names; then the other-sources index: the program's sessions)"]
    if GATHERED_HEAD in prompt:
        held.append(f"what the gatherer brought from outside the packet, under `{GATHERED_HEAD}` (its excerpts, its "
                    "labelled summaries, and the answers it got from the program's agents)")
    if CURRENT_HEAD in prompt:
        held.append("the newest Conductor messages in whole rounds")
    if THREAD_HEAD.splitlines()[0] in prompt:
        held.append("the earlier questions whose answers this one needs, whole")
    material = ("**Your material is already in this message**, below `# The material`: " + "; ".join(held)
                + "; and Dan's question, last. You hold it: do not re-read it, and you need not read your socket, "
                "which holds this brief.")
    if gathered and run.get("packetPath"):
        material += (f" The whole packet is at {run['packetPath']}; search it with `rg -n` before reaching for "
                     "Workflowy.")
    waiting = waiting_paragraph(run)
    opening = (f"You are a QUICK WORKER answering one question about one program for the boom, with tools. Program: "
               f"{title} ({target}). Run {run.get('runId')}. This is a question, not a task: research, then write the "
               "answer file.")
    work = ("**Work.** Start from what you hold and what the gatherer found. Look something up only when the answer "
            "turns on it: a record the material cites, a term it does not define, what the code does now, what a "
            "session said. Stop when the next lookup would not change the answer.")
    asked, merge = "The gatherer's Q&As are in your material: never re-ask those.", None
    if isinstance(run.get("delta"), dict):
        # A question's delta: E2's four tested paragraphs ([ap:10RGBW]); everything else in the brief is the same.
        parts = _delta_parts(run, title, target, prompt)
        opening, material, work, asked, merge = (parts[name] for name in ("opening", "material", "work", "asked",
                                                                           "merge"))
    brief = "\n\n".join([
        opening,
        material,
        *([waiting] if waiting else []),
        work + "\n"
        "- Read-only, anywhere: Workflowy by handle (archives too), `node.search` and `slice_group.sift`, renders "
        "headings-only first; Project Maps, Slice Catalogs and `beacon.snippet` for code (the clauses below say how); "
        f"repository files; `bash {launcher} peek --sid … --index` and `bash {launcher} search …` for what a session "
        f"did; `bash {launcher} view {_quoted(target)} -v --no-summary`.\n"
        f"- **Ask.** Dan, on asking the program's agents: {DAN_ON_ASKING} Ask the Conductor first, or the agent the "
        "sessions index shows did the work when it clearly knows better, and ask again when that helps: one specific "
        f"question per ask, with handles. {asked} An idle agent: "
        "the command below, in the foreground; on exit 2 run its `--wait-on` line again, never resending. A running "
        "agent: ask the Conductor to relay, with the request at the end of this brief. A trimmed agent: read its "
        "history. Label every answer as that agent's word, and check what can be checked.\n"
        + ("- No web lookups when this program declares restricted exclusions.\n" if exclusions else
           "- Web lookups: only public references, never with program content in the query.\n")
        + "- Check your context before a large read. At your context target, stop looking and answer with what you "
        "have. Save a usable answer early and update it as you go.\n\n"
        f"How to ask, the question in a quoted heredoc:\n```\nbash {launcher} ask ‹id or {_quoted(target)}› "
        f"{ask_flags} <<'EOF'\n‹the question›\nEOF\n```",
        *([merge] if merge else []),
        "**Never** write in Workflowy (no `## Result`: the boom records your answer, and `ask` writes its own Q&A); "
        "change code, records or the program; steer or rule; start helpers; run `oc.sh view` with a summary (`-v` "
        "without `--no-summary`, `--hint`, `--tools`, `--refresh`); refresh a map or cache; restart anything; open a "
        "browser.",
        f"Answer file: {answer_path}\nUnchecked file: {unchecked_path}\n\n"
        f"**What Dan reads.** Write the whole answer in UTF-8 to {answer_path}; only that file reaches Dan, not chat. "
        f"If important work remains unchecked, write it plainly in {unchecked_path}: that file marks the answer "
        "partial and is shown verbatim. Otherwise leave the unchecked file absent. No chat marker is needed. "
        "Answer first, in plain words, then the detail "
        "that makes it trustworthy. Define the program's own terms where you use them (one plain line, and where "
        "each is defined). Keep measured, claimed, planned and inferred apart, each number with what it was compared "
        "against. Cite the records you used (the AP, a file at its commit, session coordinates) and say which you "
        "checked yourself. Say plainly where the records are silent. Keep the purpose and any material contrary "
        "evidence or open obligation in view; a \"where does it stand\" question takes the boom's usual opening "
        "sentences and FOR · THE STORY SO FAR · STATUS.",
        # [ap:UZA2ED] tweak 1: the sealed writer's rules, from the code as it is now, never retyped.
        "These are the rules the boom's sealed writer follows; they apply to your answer. Their FOR · THE STORY SO "
        "FAR · STATUS shape is for a question about where the program stands; any other question is answered "
        "directly, as their last paragraph says.\n\n" + SYSTEM + FOCUS_SYSTEM,
        f"**A running agent, through its Conductor.** Ask the Conductor (`bash {launcher} ask {_quoted(target)} "
        f"{ask_flags}`, the request in the heredoc) with this request, the ‹…› filled in:\n\n"
        + chained_ask_request("answering agent", launcher=launcher, target=target,
                              waiting=[seat["session"] for seat in waiting_seats(run)])])
    guidance = "\n\n".join(["## Tool guidance: three worker clauses, verbatim", CLAUSES_LINE,
                            *(f"### {handle}\n\n{text}" for handle, text in clauses)])
    attachment = "\n\n".join([brief, guidance, "# The material", prompt])
    paths = {"brief": research._write(scratch / "answer-brief.md", brief),
              "attachment": research._write(scratch / "answer-first-message.md", attachment),
              "log": str(scratch / "answerer.log"), "answer": str(answer_path), "unchecked": str(unchecked_path)}
    if gathered and run.get("packetPath"):
        paths["packet"] = str(run["packetPath"])
    return {"brief": brief, "attachment": attachment, "paths": paths}


def _coalesced(messages) -> list[dict]:
    """Assistant messages that share one provider message id merged at the first one's place (a Claude response's
    content blocks are one reply; its last usage stands), so each reply is one text; the input is not changed."""
    out, by_id = [], {}
    for m in messages or []:
        if msg_type(m) == "assistant" and m.get("id"):
            first = by_id.get(m["id"])
            if first is not None:
                first["content"] = first["content"] + list(m.get("content") or [])
                if m.get("tokens"):
                    first["tokens"] = m["tokens"]
                continue
            m = by_id[m["id"]] = {**m, "content": list(m.get("content") or [])}
        out.append(m)
    return out


def _is_ask(tool: dict) -> bool:
    """A shell call that asks one of the program's agents (`oc.sh ask` being run), on any backend: Claude Code's
    `Bash`, OpenCode's `shell`, or Neon's `run_command`. A --wait-on that collects an earlier ask, --help, or a
    command that only reads oc_ask.py asks nothing; only the ask's own arguments are read for the flags, so a
    question that mentions either flag in its heredoc still counts."""
    data = tool.get("input")
    command = (
        str(data.get("command") or data.get("CommandLine") or "")
        if isinstance(data, dict)
        else str(data or "")
    )
    call = _ASK_CALL.search(command)
    if str(tool.get("name") or "").lower() not in SHELL_TOOLS or not call:
        return False
    words = _SHELL_OPERATOR.split(command[call.end():].split("\n", 1)[0], 1)[0].split()
    return not any(word in ("--help", "-h") or word.split("=", 1)[0] == "--wait-on" for word in words)


def seat_usage(messages) -> dict:
    """The seat's summed usage, model call count, largest input including cache, tool calls and asks."""
    usage = {"input": 0, "cacheRead": 0, "cacheWrite": 0, "output": 0}
    model_calls = peak_input = tool_calls = asks = 0
    for m in _coalesced(messages):
        if msg_type(m) != "assistant":
            continue
        tokens = msg_tokens(m)
        model_calls += 1
        peak_input = max(peak_input, tokens["input"] + tokens["cache"]["read"] + tokens["cache"]["write"])
        usage["input"] += tokens["input"]
        usage["cacheRead"] += tokens["cache"]["read"]
        usage["cacheWrite"] += tokens["cache"]["write"]
        usage["output"] += tokens["output"] + tokens["reasoning"]
        for tool in msg_tools(m):
            tool_calls += 1
            asks += _is_ask(tool)
    return {"usage": usage, "modelCalls": model_calls, "peakInputTokens": peak_input or None,
            "toolCalls": tool_calls, "asks": asks}


def _seconds(messages, mid, fallback: float) -> float:
    """From the boom's first input to the seat's last reply, by the transcript's own clocks; else the call's time."""
    start = next(((m.get("time") or {}).get("created") for m in messages or [] if m.get("id") == mid), None)
    ends = [(m.get("time") or {}).get("completed") or (m.get("time") or {}).get("created")
            for m in messages or [] if msg_type(m) == "assistant"]
    ends = [end for end in ends if end]
    if start and ends and max(ends) >= start:
        return round((max(ends) - start) / 1000, 1)
    return round(fallback, 1)


def _read_session_row(sid: str, *, room: Any = None) -> dict[str, Any]:
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        ans = active_room.session(sid, live=False)
        if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
            err = ans.get("error") if isinstance(ans, dict) else ans
            code = err.get("code") if isinstance(err, dict) else None
            if code == "not_found":
                raise AnswerError(f"no_session_row: {sid}", code="no_session_row")
            raise AnswerError(f"Room.session({sid}) unreadable: {err}", code="room_unreadable")
        data = ans.get("data")
        if not isinstance(data, dict):
            raise AnswerError(f"no_session_row: {sid}", code="no_session_row")
        return data
    finally:
        if owned:
            active_room.store.close()


def _stamp_ms(value: Any) -> int | None:
    """Convert an ISO-8601 timestamp or numeric epoch (seconds or milliseconds) to epoch milliseconds."""
    if type(value) in (int, float):
        return int(value * 1000) if 0 < value < 1e11 else int(value)
    if isinstance(value, str) and value.strip():
        try:
            at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return int(at.replace(tzinfo=at.tzinfo or timezone.utc).timestamp() * 1000)
        except ValueError:
            return None
    return None


def _decode_tool_input(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


def _claude_items_to_messages(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize claude_records.read_conversation()['items'] into seat_usage/_seconds message shape."""
    out: list[dict[str, Any]] = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        created = _stamp_ms(item.get("timestamp"))
        if kind == "assistant":
            parts: list[dict[str, Any]] = []
            latest = created
            for block in item.get("content") or ():
                if not isinstance(block, dict):
                    continue
                for ts_key in ("timestamp", "result_timestamp"):
                    ts_ms = _stamp_ms(block.get(ts_key))
                    if ts_ms is not None and (latest is None or ts_ms > latest):
                        latest = ts_ms
                btype = block.get("type")
                if btype == "text":
                    parts.append({"type": "text", "text": block.get("text") or ""})
                elif btype in ("thinking", "redacted_thinking"):
                    parts.append({"type": "reasoning", "text": block.get("thinking") or ""})
                elif btype == "tool_use":
                    status = block.get("status") or "pending"
                    tuid = block.get("tool_use_id")
                    parts.append(
                        {
                            "type": "tool",
                            "id": tuid,
                            "callID": tuid,
                            "name": block.get("name") or "?",
                            "state": {
                                "status": "running" if status == "pending" else status,
                                "input": block.get("input"),
                            },
                        }
                    )
            time_obj: dict[str, Any] = {"created": created}
            if latest is not None and (item.get("stop_reason") or (created is not None and latest > created)):
                time_obj["completed"] = latest
            msg: dict[str, Any] = {
                "id": item.get("id"),
                "type": "assistant",
                "time": time_obj,
                "content": parts,
            }
            usage = item.get("usage")
            if isinstance(usage, dict):
                msg["tokens"] = {
                    "input": usage.get("input_tokens") or 0,
                    "output": usage.get("output_tokens") or 0,
                    "reasoning": 0,
                    "cache": {
                        "read": usage.get("cache_read_input_tokens") or 0,
                        "write": usage.get("cache_creation_input_tokens") or 0,
                    },
                }
            out.append(msg)
        elif kind in ("user", "synthetic", "task-notification"):
            out.append(
                {
                    "id": item.get("id"),
                    "type": "synthetic" if kind == "task-notification" else kind,
                    "time": {"created": created},
                    "text": item.get("text") or "",
                }
            )
    return out


def _agy_rows_to_messages(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize agy_records.read_conversation()['rows'] into seat_usage/_seconds message shape.

    Each PLANNER_RESPONSE/MODEL step is one assistant model call carrying its usage and planned
    tool calls; following GENERIC/MODEL tool-execution steps fold completion timestamps (and any
    unplanned tool calls) onto the preceding assistant call without fabricating extra model calls.
    """
    out: list[dict[str, Any]] = []
    planned_call_ids: set[str] = set()
    last_assistant: dict[str, Any] | None = None

    for row in rows or ():
        if not isinstance(row, dict):
            continue
        ntype = row.get("native_type")
        nsrc = row.get("native_source")
        nstatus = row.get("native_status")
        at = row.get("created_at_ms")
        if at is None:
            at = _stamp_ms(row.get("time"))

        if (ntype, nsrc) == ("USER_INPUT", "USER_EXPLICIT"):
            if row.get("result_frame"):
                continue
            out.append(
                {
                    "id": row.get("uuid"),
                    "type": "user",
                    "time": {"created": at},
                    "text": row.get("text") if isinstance(row.get("text"), str) else "",
                }
            )
            last_assistant = None
            continue

        if (ntype, nsrc) == ("USER_INPUT", "SYSTEM_SDK"):
            if row.get("result_frame"):
                continue
            out.append(
                {
                    "id": row.get("uuid"),
                    "type": "synthetic",
                    "time": {"created": at},
                    "text": row.get("text") if isinstance(row.get("text"), str) else "",
                }
            )
            continue

        if (ntype, nsrc) == ("SYSTEM_MESSAGE", "SYSTEM"):
            out.append(
                {
                    "id": row.get("uuid"),
                    "type": "synthetic",
                    "time": {"created": at},
                    "text": row.get("text") if isinstance(row.get("text"), str) else "",
                }
            )
            continue

        if (ntype, nsrc) == ("PLANNER_RESPONSE", "MODEL"):
            parts: list[dict[str, Any]] = []
            thinking = row.get("thinking")
            if isinstance(thinking, str) and thinking:
                parts.append({"type": "reasoning", "text": thinking})
            text = row.get("text")
            if isinstance(text, str) and text:
                parts.append({"type": "text", "text": text})
            for tc in row.get("tool_calls") or ():
                if not isinstance(tc, dict):
                    continue
                cid = tc.get("id")
                if isinstance(cid, str) and cid:
                    planned_call_ids.add(cid)
                parts.append(
                    {
                        "type": "tool",
                        "id": cid if isinstance(cid, str) and cid else None,
                        "callID": cid if isinstance(cid, str) and cid else None,
                        "name": tc.get("name") or "?",
                        "state": {
                            "status": "completed" if nstatus == "DONE" else "error" if nstatus in ("ERROR", "INVALID", "CANCELED") else "running",
                            "input": _decode_tool_input(tc.get("args", tc.get("input"))),
                        },
                    }
                )
            time_obj: dict[str, Any] = {"created": at}
            if at is not None and nstatus in ("DONE", "ERROR"):
                time_obj["completed"] = at
            msg: dict[str, Any] = {
                "id": row.get("uuid"),
                "type": "assistant",
                "time": time_obj,
                "content": parts,
            }
            usage = row.get("usage")
            if (
                isinstance(usage, dict)
                and type(usage.get("input_tokens")) is int
                and usage["input_tokens"] >= 0
                and type(usage.get("cache_read_tokens")) is int
                and usage["cache_read_tokens"] >= 0
            ):
                out_tok = usage.get("output_tokens")
                msg["tokens"] = {
                    "input": usage["input_tokens"],
                    "output": out_tok if type(out_tok) is int and out_tok >= 0 else 0,
                    "reasoning": 0,
                    "cache": {"read": usage["cache_read_tokens"], "write": 0},
                }
            out.append(msg)
            last_assistant = msg
            continue

        if (ntype, nsrc) == ("GENERIC", "MODEL"):
            unplanned_parts: list[dict[str, Any]] = []
            for call in row.get("calls") or ():
                if not isinstance(call, dict):
                    continue
                native_cid = call.get("nativeCallId")
                if isinstance(native_cid, str) and native_cid in planned_call_ids:
                    continue
                cid = native_cid or call.get("id")
                unplanned_parts.append(
                    {
                        "type": "tool",
                        "id": cid if isinstance(cid, str) and cid else None,
                        "callID": call.get("id"),
                        "name": call.get("name") or "?",
                        "state": {
                            "status": "completed" if call.get("status") == "stored" else str(call.get("status") or "pending"),
                            "input": call.get("previewData"),
                        },
                    }
                )
            if last_assistant is not None:
                if at is not None:
                    prev_end = last_assistant["time"].get("completed") or last_assistant["time"].get("created")
                    if prev_end is None or at > prev_end:
                        last_assistant["time"]["completed"] = at
                if unplanned_parts:
                    last_assistant["content"].extend(unplanned_parts)
            elif unplanned_parts:
                msg = {
                    "id": row.get("uuid"),
                    "type": "assistant",
                    "time": {"created": at, **({"completed": at} if at is not None else {})},
                    "content": unplanned_parts,
                }
                out.append(msg)
                last_assistant = msg
    return out


# @beacon[
#   id=oc-view-answer@read_conversation,
#   slice_labels=opc-boom,opc-addressing,
#   kind=ast,
#   comment=Read an answerer seat's conversation strictly by Room.session(S).engine, transcript_path, and (for Neon) recorded engine_session_id via opencode_records, claude_records['items'], or agy_records['rows'], normalizing into seat_usage/_seconds message shape and raising CopyUnavailableError when copy or Neon engine_session_id is absent.,
# ]
def read_conversation(sid: str, *, room: Any = None, session: dict[str, Any] | None = None) -> list[dict]:
    """Read conversation strictly by (engine, transcript_path, engine_session_id) from Room.session(S) with zero prefix guessing."""
    row = session if isinstance(session, dict) else _read_session_row(sid, room=room)
    engine = str(row.get("engine") or "").strip().lower()
    if not engine:
        raise AnswerError(f"no_session_engine: {sid}", code="no_session_engine")
    if engine == "opencode":
        import opencode_records
        from oc_view_reports import _opencode_messages_for_view

        conv = opencode_records.read_conversation(sid)
        return _opencode_messages_for_view(conv.get("messages") or [])
    transcript_path = row.get("transcript_path")
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        raise CopyUnavailableError(
            f"copy unavailable: {sid} ({engine}) has no transcript_path",
            code="copy_unavailable",
        )
    if engine == "claude":
        import claude_records

        try:
            conv = claude_records.read_conversation(transcript_path)
        except claude_records.CopyUnavailableError as error:
            raise CopyUnavailableError(str(error), code="copy_unavailable") from error
        return _claude_items_to_messages(conv.get("items") or [])
    if engine == "antigravity":
        import agy_records

        engine_sid = row.get("engine_session_id")
        if not isinstance(engine_sid, str) or not engine_sid.strip():
            raise CopyUnavailableError(
                f"copy unavailable: {sid} (antigravity) has no recorded engine_session_id",
                code="copy_unavailable",
            )
        try:
            conv = agy_records.read_conversation(
                transcript_path,
                engine_session_id=engine_sid.strip(),
                host_session_id=sid,
                retained=row.get("run_dir"),
                include_tool_bodies=False,
            )
        except agy_records.CopyUnavailableError as error:
            raise CopyUnavailableError(str(error), code="copy_unavailable") from error
        return _agy_rows_to_messages(conv.get("rows") or [])
    raise AnswerError(f"unsupported_engine: {engine} ({sid})", code="unsupported_engine")


# @beacon[
#   id=oc-view-answer@seat_provenance,
#   slice_labels=opc-boom,opc-room-api,
#   kind=ast,
#   comment=Read answerer seat provenance (login, context_window) strictly from Room.session(S) with zero host RPCs or error swallows.,
# ]
def seat_provenance(sid: str, model: str | None = None, *, room: Any = None) -> tuple[str | None, int | None]:
    """Read (login, context_window) strictly from Room.session(S); fail visibly on Room errors."""
    del model
    row = _read_session_row(sid, room=room)
    login = row.get("login")
    window = row.get("context_window")
    return (
        str(login).strip() if isinstance(login, str) and login.strip() else None,
        int(window) if type(window) is int and window > 0 else None,
    )


def _minutes(seconds) -> str:
    if not isinstance(seconds, (int, float)):
        return "? min"
    return f"{round(seconds)} s" if seconds < 60 else f"{round(seconds / 60)} min"


def _count(value: int) -> str:
    return f"{value / 1e6:.1f}M" if value >= 1_000_000 else f"{round(value / 1000)}K" if value >= 1000 else str(value)


def answerer_line(answerer) -> str:
    """The tool answer's provenance header: `🧰 Answer · … · context in use: 155K input tokens (largest single call;
    15.5% of a 1.0M window) · total input: 1.3M tokens summed over all 9 model calls · 17K out`."""
    info = answerer if isinstance(answerer, dict) else {}
    model, effort, agent = info.get("model"), info.get("effort"), info.get("agent")
    pinned = f"{model}:{effort}" if model and effort else str(model or agent or "?")
    backend = info.get("backend") or (seat.seat_backend(agent, None) if agent else None)
    where = {"claude": "on Max", "antigravity": "on Antigravity"}.get(backend, "on OpenCode")
    usage = info.get("usage") or {}
    read = sum(usage.get(key) or 0 for key in ("input", "cacheRead", "cacheWrite"))
    calls, asks = info.get("toolCalls") or 0, info.get("asks") or 0
    model_calls = info.get("modelCalls")
    span = ("1 model call" if model_calls == 1 else
            f"all {model_calls} model calls" if model_calls is not None else "all model calls")
    peak, window = info.get("peakInputTokens"), info.get("contextWindowTokens")
    context = "largest single call not recorded"
    if peak is not None:
        share = f"; {peak / window:.1%} of a {_count(window)} window" if window else ""
        context = f"{_count(peak)} input tokens (largest single call{share})"
    line = (f"🧰 Answer · {pinned}{f' ({agent})' if agent and agent != pinned else ''} {where} · "
            f"{calls} tool call{'' if calls == 1 else 's'} · {asks} ask{'' if asks == 1 else 's'} · "
            f"{_minutes(info.get('seconds'))} · context in use: {context} · "
             f"total input: {_count(read)} tokens summed over {span} · {_count(usage.get('output') or 0)} out")
    if info.get("usageUnavailable"):
        reason = info["usageUnavailable"]
        detail = "native usage unavailable" if reason == "unavailable" else f"native usage unavailable: {reason}"
        timing = info.get("timing")
        when = timing if isinstance(timing, str) else _minutes(info.get("seconds"))
        line = (
            f"🧰 Answer · {pinned}{f' ({agent})' if agent and agent != pinned else ''} {where} · "
            f"{when} · {detail}"
        )
    if info.get("completionTurn"):
        line += " · written after one nudge for a missing or unusable answer file"
    if info.get("fallback"):
        previous = info["seats"][0]
        end = previous.get("end") or {}
        line += f" · after {previous['agent']} ended {end.get('phase') or 'unknown'}"
        if end.get("category"):
            line += f" ({end['category']})"
        if previous.get("reasons"):
            line += ": " + "; ".join(previous["reasons"])
    if (info.get("end") or {}).get("phase") in ("attention", "gone"):
        line += f" · incomplete ({info['end'].get('category') or info['end']['phase']})"
        if info.get("reasons"):
            line += ": " + "; ".join(info["reasons"])
    return line


# @beacon[
#   id=oc-view-answer@answer,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Run the answering stage via run_stage_seat with declared model_window (failing closed when undeclared) and Room.session(S) provenance; a written answer.md succeeds on its own when optional conversation/usage reads fail (timing, message_count, tool_count read 'not known', never 0, with usageUnavailable recorded).,
# ]
async def answer(run: dict, prompt: str, *, wf=None, progress=None, room: Any = None, catalog_path: str | Path | None = None) -> dict:
    """One file-backed answer in the sealed writer's result shape; deliverable succeeds even if conversation is unavailable."""
    from oc_view_cache import tool_numbers
    from oc_view_summary import summary_result

    began = time.monotonic()
    launch: dict[str, Any] = {"model": None, "effort": None}
    facts: dict[str, Any] = {}
    title = str(run.get("title") or run.get("target") or "program")
    owned = None

    async def report(**updates):
        rows = (updates.get("seats") or run.get("seats") or {}).get("answerer") or []
        if rows:
            row = rows[-1]
            updates.update(
                answerSessionId=row["session"],
                answerSocket=row["socket"],
                answerPath=row["deliverable"],
                uncheckedPath=row.get("unchecked"),
                answerCompletionSocket=row.get("nudgeSocket"),
            )
            facts.update(
                agent=row["agent"],
                sessionId=row["session"],
                socket=row["socket"],
                completionTurn=row["nudged"],
                end=row["end"],
                reasons=row["reasons"],
                seats=rows,
            )
        run.update(updates)
        await research._notify(progress, **updates)

    try:
        scratch = Path(str(run["scratch"]))
        scratch.mkdir(parents=True, exist_ok=True)
        log = str(scratch / "answerer.log")
        if wf is None:
            from oc_view import Workflowy

            owned = Workflowy()
            wf = await owned.__aenter__()

        async def prepare(row, parent):
            folder = Path(row["attemptDir"])
            prepared = prepare_answer({**run, "answerScratch": str(folder)}, prompt, clauses=await read_clauses(wf))
            row["deliverable"], row["unchecked"] = prepared["paths"]["answer"], prepared["paths"]["unchecked"]
            for path in (row["deliverable"], row["unchecked"]):
                Path(path).unlink(missing_ok=True)
            row["inputs"] = prepared["paths"]
            row["socket"] = await research._capture_socket(
                wf,
                parent or run.get("gathererParent") or run.get("result"),
                "🧰 Boom answer · " + title,
                prepared["brief"],
            )

        def start(row, allocated):
            model_id = str(row["model"]).partition("#")[0]
            window = model_window(model_id, catalog_path=catalog_path)
            ceiling = (run.get("tools") or {}).get("ceiling") or tool_numbers(None)["ceiling"]
            target = seat_target(window, ceiling)
            return research._start_one(
                row,
                socket=row["socket"],
                title="Boom answer · " + title,
                log_path=log,
                allocated=allocated,
                launcher=LAUNCHER,
                default_row=DEFAULT_ROW,
                target=target,
                socket_result=False,
                kind="boom",
                program=(None if run.get("programless") else run.get("program")),
                exclusions=run.get("exclusions") or (),
                producer_key=row["attemptKey"],
                attachment=Path(row["inputs"]["attachment"]).read_text(encoding="utf-8"),
            )

        async def check(row):
            text = Path(row["deliverable"]).read_text(encoding="utf-8")
            if not text.strip():
                raise research.ResearchError("The answer file is blank.")
            unchecked = Path(row["unchecked"])
            return text, unchecked.read_text(encoding="utf-8") if unchecked.is_file() else None

        await report(phase="summarizing")
        row, (text, unchecked) = await research.run_stage_seat(
            run,
            "answerer",
            prepare=prepare,
            start=start,
            check=check,
            wf=wf,
            log=log,
            progress=report,
            room=room,
        )
        sid, socket = row["session"], row["socket"]
        session_row = await asyncio.to_thread(_read_session_row, sid, room=room)
        engine = str(session_row.get("engine") or "not recorded").strip().lower()
        model_raw = str(session_row.get("model") or row["model"]).partition("#")[0]
        launch = {
            "agent": row["agent"],
            "model": model_raw.split("/", 1)[-1] if engine == "claude" and "/" in model_raw else model_raw,
            "effort": session_row.get("variant") or row["variant"],
            "backend": engine,
        }
        account = session_row.get("login")
        native_window = session_row.get("context_window")
        declared_window = model_window(model_raw, catalog_path=catalog_path)

        try:
            messages = await asyncio.to_thread(read_conversation, sid, room=room, session=session_row)
            spend = seat_usage(messages)
            first = next((m.get("id") for m in messages if msg_type(m) == "user"), None)
            seconds_val: float | str = _seconds(messages, first, time.monotonic() - began)
            timing_val: float | str = seconds_val
            message_count: int | str = len(messages)
            tool_count: int | str = spend["toolCalls"]
        except (CopyUnavailableError, AnswerError, OSError, ValueError, RuntimeError) as error:
            spend = {
                "usage": {key: None for key in ("input", "cacheRead", "cacheWrite", "output")},
                "modelCalls": None,
                "peakInputTokens": None,
                "toolCalls": "not known",
                "asks": "not known",
            }
            facts["usageUnavailable"] = str(error) or type(error).__name__
            seconds_val = "not known"
            timing_val = "not known"
            message_count = "not known"
            tool_count = "not known"

        usage = spend["usage"]
        facts.update(
            spend,
            **launch,
            sessionId=sid,
            socket=socket,
            contextWindowTokens=native_window or declared_window,
            timing=timing_val,
            message_count=message_count,
            tool_count=tool_count,
            messages=message_count,
            seconds=seconds_val,
            seats=run["seats"]["answerer"],
            fallback=row["rung"] > 0,
            requested=run["seats"]["answerer"][0]["agent"],
        )
        partial = (
            "unchecked"
            if unchecked is not None
            else (row["end"].get("category") or row["end"]["phase"] if row["end"]["phase"] != "done" else None)
        )
        if partial is not None:
            facts["partialReason"] = partial
            reason = (
                "Important work remains unchecked."
                if unchecked is not None
                else f"The answering turn ended {row['end']['phase']} ({partial})."
            )
            text = f"Partial answer — {reason}\n\n{text}"
            if unchecked is not None:
                text += "\n\nUnchecked work (verbatim):\n" + unchecked
        writer_usage = {
            "input_tokens": usage["input"],
            "output_tokens": usage["output"],
            "cache_read_input_tokens": usage["cacheRead"],
            "cache_creation_input_tokens": usage["cacheWrite"],
        }
        return {
            "status": "ready",
            "error": None,
            "text": text,
            "seconds": seconds_val,
            "timing": timing_val,
            "message_count": message_count,
            "tool_count": tool_count,
            "usage": {**usage, **writer_usage},
            "model": launch["model"],
            "effort": launch["effort"],
            "account": account,
            "route": {"backend": launch["backend"], "seat": sid, "launcher": LAUNCHER},
            "cached": False,
            "at": time.time(),
            "answerer": facts,
        }
    except (SystemExit, Exception) as error:
        failed = summary_result(
            "unavailable",
            model=launch["model"],
            effort=launch["effort"],
            error=NO_NEW_ANSWER + (str(error) or type(error).__name__),
        )
        return {**failed, "answerer": facts}
    finally:
        if owned is not None and wf is not None:
            await owned.__aexit__(None, None, None)
