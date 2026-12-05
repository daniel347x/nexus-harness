"""The boom's answering agent (tool mode): one fresh programless quick seat answers a question, Dan's or an agent's, its
material inline.

``answer(run, prompt, *, wf=None, progress=None)`` is the async adapter the owner (oc_view_run._execute) calls in tool
mode in place of the sealed writer (oc_view_summary.summarize_one), and returns the same result shape plus
``answerer``. One call, one build: it reads the three worker clauses live once, writes the brief (Appendix A of the
specification [ap:GMOCN3], with the sealed writer's own SYSTEM and FOCUS_SYSTEM pasted verbatim: [ap:UZA2ED] tweak 1),
captures the socket ``🧰 Boom answer · ‹title›`` under the run's ``gathererParent`` (it holds the brief only), and
starts ONE fresh programless quick seat (default ``quick-opus55-xhigh``; launch stamp ``oc_view.answer`` ·
``MGR_TOOL.boom``; context target (C + 150K) ÷ its window) whose first message carries the brief, the clauses and the
whole material inline (oc_seat.start_quick's attachment). It waits for the seat (540-second windows re-armed on exit 2,
no total deadline) and returns every assistant message the seat wrote after the boom's own last input, labelled
(oc_ask.combined), with its usage, tool calls, asks and provenance. A run that already names its seat
(``answerSessionId`` and ``answerSocket``: an owner restarted mid-answer) is collected, never started twice.

Start refusals: the Claude seat cap (exit 7) is retried every 30 s for up to 10 minutes, a note on the receipt
meanwhile; the Max quota (exit 6) and anything else fail at once; the provider never switches silently. Under 600
characters in chat in all, one completion turn follows (a child socket through oc_seat.cmd_resume) and the capture is
that turn's. Every failure is the sealed writer's own unavailable result, so the owner's check, its one-hour retry
and the known account on show apply unchanged. Nothing is written inside the program, and no account, cache entry
or answer AP is written here. Contract: [ap:547BDB] §1; specification [ap:GMOCN3] §7.

``progress(**changes)`` (sync or async, the owner's receipt writer) gets ``phase="summarizing"`` and ``answerAgent``
first, then ``answerSocket`` and ``answerSessionId`` the moment each exists, ``answerNote`` while it waits for a free
seat, and ``answerCompletionSocket`` when a completion turn is asked for (a restarted owner collects that turn).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import oc_ask as ask
import oc_backend
import oc_common as common
import oc_pack as pack
import oc_seat as seat
import oc_view_research as research
from oc_client import msg_text, msg_tokens, msg_tools, msg_type
from oc_running import brief as _brief

DEFAULT_ANSWER_AGENT = "quick-opus55-xhigh"
ANSWER_AGENT_ENV = "OC_VIEW_ANSWER_AGENT"
LAUNCHER, DEFAULT_ROW = "oc_view.answer", "MGR_TOOL.boom"
WAIT_SECONDS = research.WAIT_SECONDS          # one native wait window, never an answer deadline
CAP_RETRY_SECONDS, CAP_RETRY_LIMIT = 30, 600  # the Claude seat cap (exit 7): every 30 s, for up to 10 minutes
CAPTURE_GUARD_CHARACTERS = 600                # less than this in chat in all: one completion turn
# PROJECT MAP — FOR WORKERS, SLICE CATALOG, BEACON SLICE READS: read live by the build, pasted verbatim.
CLAUSES = ("[ap:SIICV9]", "[ap:70F9IK]", "[ap:FUQ5BQ]")
CLAUSES_LINE = "You only read: their rules about changing code, beacons and dispatch fields do not apply to you."
COMPLETION = "Write the whole answer here in chat now: Dan reads only what you write in chat."
PARTIAL_INSTRUCTION = ("If important work remains unchecked, start your final chat reply with the exact line "
                       "`## PARTIAL`, then give what you can answer and say what you could not check. Otherwise "
                       "do not use that marker.")
NO_NEW_ANSWER = "No new answer: "
GATHERED_HEAD = "## Gathered for this question"  # build_prompt's heading for the gatherer's outside material
CURRENT_HEAD = "## Newest current Conductor / primary-worker material"
# Dan on asking (Manager-Session-288), verbatim: specification §8.1. The gatherer's tool-mode brief quotes it too.
DAN_ON_ASKING = ('"whatever the worker is in the program that actually has in its context the actual using of the '
                 'tools, the actual reading of the material ... they have developed a *semantic universe* that is '
                 'maybe different from the semantic universe of all of the material that\'s been now sent to be '
                 'available even to the gatherer. Why not allow that to be taken advantage of? ... How do you gain '
                 'access to that semantic universe? Well, why not ask those things a question? Just ask them. Let them '
                 'take advantage of the context they have to do your work for you for free. It minimizes the tool '
                 'calls."')
# `oc.sh ask` (or oc_ask.py) being run: at the start of a command, after a separator, or after bash, sh or python;
# the same path in another command's arguments (rg, sed, cat reading the code) asks nothing.
_ASK_CALL = re.compile(r"(?:^|[\n;&|(]|\b(?:bash|sh|python3?)\s)\s*[\"']?[^\s\"';&|()]*"
                       r"(?:oc\.sh[\"']?\s+ask\b|oc_ask\.py\b)")
_SHELL_OPERATOR = re.compile(r"[|&;<>]")   # where an ask's own arguments end: a pipe, redirect, heredoc, next command
SHELL_TOOLS = {"bash", "shell"}            # a shell call's tool name, lowercased: Claude Code's Bash, OpenCode's shell
_HANDLE = re.compile(r"\[ap:[A-Za-z0-9]+\]")

_clock = time.monotonic   # the seat-cap retry's clock and pause, replaced by the tests' fake clock
_sleep = asyncio.sleep


class AnswerError(RuntimeError):
    """A readable failure of the answering seat: the build fails with this one line."""


def answer_agent_choice(requested=None, *, no_chinese=False) -> str:
    """The answering agent: an explicit name (--answer-agent), else OC_VIEW_ANSWER_AGENT, else quick-opus55-xhigh.

    An unknown or non-quick name warns on stderr and uses the next default (a valid env agent, else Opus): a headless
    boom never stops because a flag was mistyped. Under the no-Chinese rule a choice outside the allow-list
    (Anthropic, OpenAI, xAI) warns too and becomes the env agent when that is allowed, else Opus."""
    explicit = (requested or "").strip()
    env = (os.environ.get(ANSWER_AGENT_ENV) or "").strip()
    known = research._registered_quick
    if explicit and known(explicit):
        agent = explicit
    elif explicit:
        agent = env if known(env) else DEFAULT_ANSWER_AGENT
        print(f"⚠️  answer agent {explicit!r} is not a registered quick agent; using {agent}", file=sys.stderr)
    elif env and known(env):
        agent = env
    else:
        if env:
            print(f"⚠️  answer agent {env!r} is not a registered quick agent; using {DEFAULT_ANSWER_AGENT}",
                  file=sys.stderr)
        agent = DEFAULT_ANSWER_AGENT
    if no_chinese and not research.non_chinese_agent(agent):
        safe = env if research.non_chinese_agent(env) else DEFAULT_ANSWER_AGENT
        print(f"⚠️  answer agent {agent!r} is not allowed under the no-Chinese rule; using {safe}", file=sys.stderr)
        agent = safe
    return agent


def answer_launch(agent: str) -> dict:
    """{agent, model, effort, backend} from the agent file, the pins start_quick itself derives (no second table):
    a Claude model by its bare id (claude-opus-5-5), an OpenCode one as provider/model."""
    model, effort = seat.agent_model(agent), seat.agent_variant(agent)
    backend = seat.seat_backend(agent, None)
    return {"agent": agent, "model": model.split("/", 1)[1] if backend == "claude" and "/" in model else model,
            "effort": effort, "backend": backend}


def agent_window(agent: str) -> int | None:
    """The known window from the context profile or OpenCode catalog, if either supplies it."""
    provider, _, model_id = seat.agent_model(agent).partition("/")
    profile = common.context_profile(model_id)
    if profile.get("window"):
        return int(profile["window"])
    if seat.seat_backend(agent, None) != "claude":
        return common.catalog_window(provider, model_id) or None
    return None


def seat_target(window: int | None, ceiling: int) -> float:
    """The answering seat's context target: the largest first message (C) plus about 150K of working room, over the
    agent's window (or the existing 1M planning fallback), never above the whole window."""
    from oc_view_cache import ANSWER_ROOM_TOKENS, ANSWER_WINDOW_TOKENS
    return min(1.0, (ceiling + ANSWER_ROOM_TOKENS) / (window or ANSWER_WINDOW_TOKENS))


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
               f"{delta.get('baseRun')}. This is a question, not a task: research, then answer in chat.")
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
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The answering agent's brief and first-message attachment (spec Appendix A): route and material, who is waiting and must not be asked or paused, work and never lines, Dan's words and the exact ask command, web rule, context check before a large read and exact final PARTIAL marker only for important unchecked work. What Dan reads includes the sealed writer's SYSTEM and FOCUS_SYSTEM verbatim. The chained ask request ends the brief; the attachment adds the three live clauses and the material with the question last. Both texts go to scratch. A question's delta (run delta, [ap:NO3P6I] §1.8) changes four paragraphs as E2's tested brief did (_delta_parts: the opening as an update, the material and its two files, the Work lead with its run-it-again line, the merge-never-append paragraph); the rest is the same.,
# ]
def prepare_answer(run: dict, prompt: str, *, clauses) -> dict:
    """→ {"brief", "attachment", "paths"}. `prompt` is build_prompt's output for this build (the question last), or
    a delta's material (oc_view_summary.delta_prompt) when `run["delta"]` names one; `clauses` the [(handle, text)]
    read_clauses returns. The brief is the socket's note and the head of the first message; the attachment adds the
    clauses and the material. Both are written to the run's scratch."""
    from oc_view_cache import opus_tokens
    from oc_view_summary import FOCUS_SYSTEM, SYSTEM, THREAD_HEAD
    scratch = pack.host_path(str(run["scratch"]))
    if not scratch.is_absolute():
        raise AnswerError(f"The answer scratch must be an absolute host-readable directory, not {scratch}.")
    scratch.mkdir(parents=True, exist_ok=True)
    target = str(run.get("target") or run.get("program"))
    title = str(run.get("title") or target)
    launcher = shlex.quote(str(Path(__file__).resolve().with_name("oc.sh")))
    gathered = run.get("route") == "gathered"
    no_chinese = research.run_no_chinese(run)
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
               f"{title} ({target}). Run {run.get('runId')}. This is a question, not a task: research, then answer in "
               "chat.")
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
        + ("- No web lookups: this program is company-facing.\n" if no_chinese else
           "- Web lookups: only public references, never with program content in the query.\n")
        + "- Check your context before a large read. At your context target, stop looking and answer with what you "
        "have. " + PARTIAL_INSTRUCTION + "\n\n"
        f"How to ask, the question in a quoted heredoc:\n```\nbash {launcher} ask ‹id or {_quoted(target)}› "
        f"{ask_flags} <<'EOF'\n‹the question›\nEOF\n```",
        *([merge] if merge else []),
        "**Never** write in Workflowy (no `## Result`: the boom records your answer, and `ask` writes its own Q&A); "
        "change code, records or the program; steer or rule; start helpers; run `oc.sh view` with a summary (`-v` "
        "without `--no-summary`, `--hint`, `--tools`, `--refresh`); refresh a map or cache; restart anything; open a "
        "browser.",
        "**What Dan reads.** Everything you write in chat reaches Dan, in order, each message under a short label, "
        "the last marked final. Keep notes along the way to a line, and write the answer together in your final "
        "message, after your last tool call, with nothing after it. Answer first, in plain words, then the detail "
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
             "log": str(scratch / "answerer.log")}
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


# @beacon[
#   id=oc-view-answer@capture_texts,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The answering seat's capture on either backend: every assistant text after the boom's own last input (by message id), oldest first, through any wake turn the seat's own background tasks opened (an OpenCode idle marker that a task's return follows is kept out), up to the next genuine prompt or steer, through oc_ask.turn_texts; Claude replies coalesced per provider message id.,
# ]
def capture_texts(messages, mid) -> list[str]:
    """Every assistant text after `mid` (the boom's own last input: its first message or a completion prompt), oldest
    first, up to the next genuine prompt or steer (oc_ask.turn_texts): a tool result or a background task's return
    is a step. Claude replies are coalesced per provider message id; an OpenCode end-of-turn marker followed by a
    background task's return (a wake turn of the seat's own) is no boundary. [] while `mid` is not there."""
    merged = _coalesced(messages)
    kept = [m for n, m in enumerate(merged)
            if not (msg_type(m) == "idle" and n + 1 < len(merged) and msg_type(merged[n + 1]) == "synthetic")]
    return ask.turn_texts(kept, mid)


def own_input(messages, marker: str, *, last: bool = False) -> str | None:
    """The id of the boom's own last input to its seat: the newest prompt naming `marker` (the answering socket for
    the first message, the completion socket for the completion prompt); unnamed, the seat's first prompt (or, for a
    completion, its newest)."""
    prompts = [m for m in messages or [] if msg_type(m) == "user" and m.get("id")]
    named = [m for m in prompts if marker and marker in msg_text(m)]
    if named:
        return named[-1]["id"]
    if prompts:
        return prompts[-1 if last else 0]["id"]
    return None


def _is_ask(tool: dict) -> bool:
    """A shell call that asks one of the program's agents (`oc.sh ask` being run), on either backend: Claude Code's
    `Bash` or OpenCode's `shell`. A --wait-on that collects an earlier ask, --help, or a command that only reads
    oc_ask.py asks nothing; only the ask's own arguments are read for the flags, so a question that mentions either
    flag in its heredoc still counts."""
    data = tool.get("input")
    command = str(data.get("command") or "") if isinstance(data, dict) else str(data or "")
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


def read_conversation(sid: str) -> list[dict]:
    """The seat's whole conversation, oldest first: a Claude transcript (oc_claude_view.messages: one reply per
    provider message id, tool results inside their calls, task notifications synthetic) or an OpenCode history."""
    if oc_backend.is_claude_handle(sid):
        import oc_claude_view
        return oc_claude_view.messages(sid)
    return common.oc_messages(sid)


def seat_provenance(sid: str, model: str) -> tuple[str | None, int | None]:
    """Best effort: the seat's login and, for Claude, the window reported by the native host for its model."""
    try:
        if oc_backend.is_claude_handle(sid):
            record = oc_backend.connect(require_seats=False, wait=False).call("state", execution_id=sid, wait=False) or {}
            account = oc_backend._frame_account(record) or {}
            window = (record.get("context_windows") or {}).get(model)
            return account.get("label"), window
        session = common.oc_session(sid)
        return session.get("account") or (session.get("metadata") or {}).get("account"), None
    except Exception:  # noqa: BLE001 - provenance only
        return None, None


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
    where = "on Max" if str(model or "").startswith("claude-") else "on OpenCode"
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
    if info.get("completionTurn"):
        line += " · written in a completion turn (its first turn put almost nothing in chat)"
    if info.get("noChinese"):
        line += " · no Chinese model (the no-Chinese rule)"
    return line


async def _capture_socket(wf, parent, name, content) -> str:
    reply = await wf.call("anchor", "point.capture", {"parent_handle": parent, "name": name, "content": content,
                                                      "ap_id": "auto", "record_kind": "socket"})
    captured = json.loads(reply) if isinstance(reply, str) else reply
    handle = (captured.get("detail") or {}).get("ap_id") or captured.get("ap_id")
    if captured.get("success") is False or not _HANDLE.fullmatch(str(handle or "")):
        raise AnswerError(f"The socket capture ({name}) returned no acknowledged AP-ID.")
    return handle


async def _start_seat(start, *, progress, started) -> str:
    """Start the seat. The Claude seat cap (exit 7, before any session exists) is retried every 30 s for up to 10
    minutes, saying so on the receipt; the quota (exit 6) and every other refusal fail at once."""
    began, attempt = _clock(), 0
    while True:
        attempt += 1
        try:
            return await asyncio.to_thread(start)
        except oc_backend.SeatError as error:
            waited = _clock() - began
            if error.exit_code != oc_backend.EXIT_CAP or started():
                raise
            if waited + CAP_RETRY_SECONDS > CAP_RETRY_LIMIT:
                raise AnswerError(f"the Claude seat cap stayed full for {round(waited / 60)} minutes "
                                  f"({attempt} attempts): no answering agent started") from error
            await research._notify(progress, answerNote=(
                f"waiting for a free Claude seat (the seat cap is full): attempt {attempt}, again every "
                f"{CAP_RETRY_SECONDS} s for up to {CAP_RETRY_LIMIT // 60} minutes"))
            await _sleep(CAP_RETRY_SECONDS)


async def _settled(sid: str, log: str, socket: str) -> dict:
    """Wait in re-armed native windows; carry this socket's terminal facts and reject a confirmed failure."""
    terminal = {"socket": socket}
    while True:
        code = await asyncio.to_thread(research._quiet_call, log, seat.wait_any, sid, WAIT_SECONDS, terminal=terminal)
        if terminal.get("reason"):
            raise AnswerError(NO_NEW_ANSWER + terminal["reason"])
        if code == 0:
            return terminal
        if code != 2:
            raise AnswerError(f"the answering agent {sid} could not be collected (native wait exit {code})")


async def _texts(sid: str, marker: str, *, last: bool) -> tuple[list[dict], str | None, list[str]]:
    messages = await asyncio.to_thread(read_conversation, sid)
    mid = own_input(messages, marker, last=last)
    return messages, mid, capture_texts(messages, mid)


def _short(texts) -> bool:
    return sum(len(text) for text in texts) < CAPTURE_GUARD_CHARACTERS


# @beacon[
#   id=oc-view-answer@answer,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Tool mode's answer in the sealed writer shape plus answerer. Launch one programless seat with the live clauses and material inline or recollect the named seat. Re-arm the native wait and fail on a matched terminal error or interruption. Capture assistant text after the boom's own input; label an exact final PARTIAL marker or a length-stopped reply with usable text. Only an ordinary short reply gets a completion turn. Preserve summed usage plus the model call count peak input and known window.,
# ]
async def answer(run: dict, prompt: str, *, wf=None, progress=None) -> dict:
    """One build's answer → summarize_one's result shape plus "answerer" ({agent, model, effort, sessionId, socket,
    toolCalls, asks, messages, completionTurn, seconds, usage, modelCalls, peakInputTokens, contextWindowTokens,
    noChinese, optional partialReason}); on failure summary_result("unavailable",
    model=…, effort=…, error=‹one line›), with the answerer facts known by then. Never raises."""
    from oc_view_cache import tool_numbers
    from oc_view_summary import summary_result
    began = time.monotonic()
    no_chinese = research.run_no_chinese(run)
    sid, socket = run.get("answerSessionId"), run.get("answerSocket")
    completion = run.get("answerCompletionSocket")
    launch = {"model": None, "effort": None}
    facts = {"agent": None, "model": None, "effort": None, "sessionId": sid, "socket": socket,
             "completionTurn": bool(completion), "noChinese": no_chinese}
    title = str(run.get("title") or run.get("target") or "program")
    owned = None
    try:
        scratch = pack.host_path(str(run["scratch"]))
        scratch.mkdir(parents=True, exist_ok=True)
        log = str(scratch / "answerer.log")
        agent = research._quiet_call(log, answer_agent_choice, run.get("answerAgent"), no_chinese=no_chinese)
        launch = answer_launch(agent)
        facts.update(agent=agent, model=launch["model"], effort=launch["effort"])
        window = await asyncio.to_thread(agent_window, agent)
        if wf is None:
            owned = common.Workflowy()
            wf = await owned.__aenter__()
        await research._notify(progress, phase="summarizing", answerAgent=agent)
        if not (sid and socket):  # a fresh build; a run naming its seat is collected, never started twice
            prepared = prepare_answer(run, prompt, clauses=await read_clauses(wf))
            if not socket:
                parent = run.get("gathererParent") or run.get("result")
                if not parent:
                    raise AnswerError("the run names no receipt Dock (gathererParent) for the answering socket")
                socket = await _capture_socket(wf, parent, "🧰 Boom answer · " + title, prepared["brief"])
            facts["socket"] = socket
            await research._notify(progress, answerSocket=socket)
            loop = asyncio.get_running_loop()
            known = {}

            def allocated(new_sid):
                known["sid"] = facts["sessionId"] = new_sid
                asyncio.run_coroutine_threadsafe(research._notify(progress, answerSessionId=new_sid), loop).result()

            target = seat_target(window, (run.get("tools") or {}).get("ceiling") or tool_numbers(None)["ceiling"])

            def start():
                return research._quiet_call(
                    log, seat.start_quick, allocated=allocated, agent=agent, socket=socket, program=None,
                    parent_seat=None, lookup_conductor=False, map_handles=[], title="Boom answer · " + title,
                    launcher=LAUNCHER, default_row=DEFAULT_ROW, target=target, attachment=prepared["attachment"])

            sid = await _start_seat(start, progress=progress, started=lambda: known.get("sid"))
            if known.get("sid") != sid:
                facts["sessionId"] = sid
                await research._notify(progress, answerSessionId=sid)
        async def collect(marker, *, last, terminal):
            messages, mid, texts = await _texts(sid, marker, last=last)
            if oc_backend.is_claude_handle(sid):
                # Claude has no OpenCode idle markers; the next prompt bounds this reply.
                own = ask.window_of(_coalesced(messages), mid) or []
                reply = next((m for m in reversed(own) if msg_type(m) == "assistant"), {})
                length = reply.get("finish") == "length"
            else:
                reply_id = terminal.get("replyId") if mid and mid == terminal.get("inputId") else None
                reply = next((m for m in messages if reply_id and m.get("id") == reply_id), {})
                length = bool(reply_id and terminal.get("finish") == "length")
            final = msg_text(reply)
            first_line, _, body = final.partition("\n")
            marked = first_line.removesuffix("\r") == "## PARTIAL" and not msg_tools(reply)
            partial = "length" if length else "unchecked" if marked else None
            if partial:
                useful = (body if marked else final).strip()
                if not useful:
                    reason = ("the reply hit its length limit before returning any answer text" if length
                              else "the agent marked the reply partial but returned no answer text")
                    raise AnswerError(NO_NEW_ANSWER + reason)
                # Keep the normal capture when it ends with this reply. Never substitute earlier progress for it.
                texts = [*texts[:-1], useful] if texts and texts[-1] == final.strip() else [useful]
            return messages, texts, partial

        marker = completion or socket
        terminal = await _settled(sid, log, marker)
        messages, texts, partial = await collect(marker, last=bool(completion), terminal=terminal)
        if not partial and _short(texts) and not completion:
            await _sleep(2)  # a transcript may trail the settled seat by a moment: look once more
            messages, texts, partial = await collect(socket, last=False, terminal=terminal)
        if not partial and _short(texts) and not completion:
            # Nothing substantial in chat (an answer put into a socket, say): one completion turn, then its texts.
            completion = await _capture_socket(wf, socket, "✍️ Boom answer · in chat · " + title,
                                               COMPLETION + "\n\nYour turn wrote almost nothing in chat, and whatever "
                                               "you put into a socket or a file never reaches him. Answer Dan's "
                                               "question in this turn's final message, after your last tool call, "
                                               "with nothing after it; write nothing in Workflowy. " + PARTIAL_INSTRUCTION)
            facts["completionTurn"] = True
            await research._notify(progress, answerCompletionSocket=completion)
            args = SimpleNamespace(sid=sid, socket=completion, model=None, variant=None, extend=False,
                                   check_only=False, force=True, window=None, land_by=None, no_wait=True,
                                   timeout=WAIT_SECONDS)
            code = await asyncio.to_thread(research._quiet_call, log, seat.cmd_resume, args)
            if code:
                raise AnswerError(f"the answering agent did not take the completion turn (resume exit {code})")
            terminal = await _settled(sid, log, completion)
            messages, texts, partial = await collect(completion, last=True, terminal=terminal)
        if not [text for text in texts if text.strip()]:
            raise AnswerError("the answering agent wrote no text in chat"
                              + (", even after the completion turn" if completion else ""))
        spend = seat_usage(messages)
        first = own_input(messages, socket)
        seconds = _seconds(messages, first, time.monotonic() - began)
        account, native_window = await asyncio.to_thread(seat_provenance, sid, launch["model"])
        usage = spend["usage"]
        facts.update(spend, sessionId=sid, socket=socket, contextWindowTokens=native_window or window,
                     messages=len([text for text in texts if text.strip()]), seconds=seconds)
        text = ask.combined(texts)
        if partial:
            facts["partialReason"] = partial
            reason = "The reply hit its length limit." if partial == "length" else "Important work remains unchecked."
            text = f"Partial answer — {reason}\n\n{text}"
        # The sealed writer's usage keys too, so whatever reads its result reads this one unchanged.
        writer_usage = {"input_tokens": usage["input"], "output_tokens": usage["output"],
                        "cache_read_input_tokens": usage["cacheRead"], "cache_creation_input_tokens": usage["cacheWrite"]}
        return {"status": "ready", "error": None, "text": text, "seconds": seconds,
                "usage": {**usage, **writer_usage}, "model": launch["model"], "effort": launch["effort"],
                "account": account, "route": {"backend": launch["backend"], "seat": sid, "launcher": LAUNCHER},
                "cached": False, "at": time.time(), "answerer": facts}
    except (SystemExit, Exception) as error:
        failed = summary_result("unavailable", model=launch["model"], effort=launch["effort"],
                                error=_brief(str(error) or type(error).__name__, 300))
        return {**failed, "answerer": facts}
    finally:
        if owned is not None and wf is not None:
            await owned.__aexit__(None, None, None)
