"""Socketless Manager forks, offline: title/kind proof, claim/age/settle, subagent guard and tripwire, room and
in-lock admission, exact Unit 2 notes, launch effort, grammar and bells, the pre-created result AP (its Dock lookup,
fallback and deletion on a refused launch). Fixtures/fakes only: no host, Workflowy, stdin or network."""
import asyncio
import inspect
import json
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_backend
import oc_claude
import oc_claude_usage
import oc_claude_view
import oc_common
import oc_doorbell
import oc_fork_packet
import oc_running
import oc_seat
import oc_telemetry
from claude_headless.host import validate_labels

REAL_START = oc_claude.start
REAL_BEGIN = oc_fork_packet.begin
MGR = "cc-" + str(uuid.UUID(int=1))
NEW = "cc-" + str(uuid.UUID(int=2))
TITLE = "Fix X"
NOW = 1_800_000_000.0


def iso(seconds_ago=0, now=NOW):
    return datetime.fromtimestamp(now - seconds_ago, timezone.utc).isoformat().replace("+00:00", "Z")


def entry(kind, content, *, mid=None, uid=None, sidechain=False, timestamp=iso()):
    message = {"role": kind, "content": content}
    if mid:
        message["id"] = mid
    return {"type": kind, "uuid": uid or str(uuid.uuid4()), "isSidechain": sidechain,
            "timestamp": timestamp, "message": message}


def bash(command, tid, *, background=True):
    inputs = {"command": command}
    if background is not None:
        inputs["run_in_background"] = background
    return {"type": "tool_use", "id": tid, "name": "Bash", "input": inputs}


def answer(tid, text="ok"):
    return {"type": "tool_result", "tool_use_id": tid, "content": text}


def write(path, entries):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return str(path)


def call_cmd(title=TITLE, *, forklift=False, equals=False):
    return (f'bash /mnt/e/x/oc.sh seat quick --fork-self{" --forklift" if forklift else ""} '
            f'--title{"=" if equals else " "}"{title}"')


def one_call_manager(*calls, background=True):
    """The Manager read, then made one or several title-only calls in one message."""
    entries = [entry("user", "Dan: fork yourself and fix X"),
               entry("assistant", [{"type": "tool_use", "id": "t0", "name": "Read", "input": {}}], mid="msg_1"),
               entry("user", [answer("t0")])]
    for i, (command, tid) in enumerate(calls or [(call_cmd(), "toolu_1")]):
        entries.append(entry("assistant", [bash(command, tid, background=background)], mid="msg_2",
                             uid=f"call-entry-{i + 1}"))
    return entries


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def proof(path, title=TITLE, *, budget=0.5, clock=None, sleep=None, **kw):
    clock = clock or Clock()

    def nap(seconds):
        clock.sleep(seconds)
        if sleep:
            sleep(seconds)
    return oc_seat.manager_fork_call(path, title, budget=budget, clock=clock, sleep=nap,
                                      **{"now": NOW, **kw})


# ------------------------------------------------------------------------------------ exact P7 notes

BELLS = {
    "done": "It runs on in the Manager's background as its doorbell on you: when you finish, it rings the Manager and prints your final message.",
    "launch": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and prints your final message, with your program's launch line if you launched one.",
    "program": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and prints your final message if you launched nothing or a full program; for a quick program it waits for that program's stop and rings once then, printing your final message with the program's.",
    "auto": "It runs on in the Manager's background as its doorbell, and you choose when it rings (your RING line, below): when you finish, or once, when the quick program you launch stops, printing your final message with the program's. If you launch nothing or a full program, it rings when you finish.",
    "none": "It has returned, ringing nothing: the Manager reads your final message when it looks.",
    "foreground": "It has returned; the Manager rings its own doorbell on you.",
}

# The auto bell's own paragraph, pinned as written for Manager-Session-318's forklift doorbell (the forklift's choice).
PINNED_RING_LINE = (
    "\n\n**Your RING line: does your report wake the Manager now?** A ring wakes the Manager, which then reads its "
    "whole conversation again, so ring at your own end only when your report is worth that now. Write `RING: NOW` "
    "when it holds something Dan should hear before the program finishes: a question or a decision only he can "
    "give; your answer to something he asked (his \"I could have sworn …\" answered \"the option never existed\"); "
    "a finding that changes what he does next or that he can use at once (the delete he asked for already exists "
    "behind press-and-hold); a restart, cost or action he will owe; a surprise (a narrower scope, another route, a "
    "launch that nearly did not happen). Write `RING: AT END` for a routine launch, whose receipt records what "
    "was asked and how you seeded it and can wait for the program's result: the call then rings once, when the "
    "program stops, with your final message above the program's. When unsure, ring now. It is the last line of "
    "your receipt's report, and so of your final message, alone and in exactly this form: `RING: NOW · ‹why, a few "
    "words›` or `RING: AT END · ‹why, a few words›`. With no launch, or a full program, the call rings when you "
    "finish whatever it says; a missing or malformed line rings now.")

# Independently pinned to P7 + Unit 2 [ap:IGHNIN] (not assembled from implementation pieces).
PINNED_QUICK = '''You are a FORK (session {sid}) of {manager}, the Claude Manager conversation of Manager-Session-{session}, copied just after the call that started you. You are a fork of the Manager, doing one job for it. Everything above is that conversation, what Dan said and what the Manager read and did, and you hold it as your own. One difference survives the copy: Dan's own messages are his words, and what the Manager wrote about what he said, decided or wants is the Manager's reading. Before you write a decision, rule or requirement into a job, Brief, spec, gate or result as Dan's, find it in his own messages above and quote it; otherwise attribute it to the Manager, or to the report it came from. The call that created you is the `oc.sh seat quick --fork-self … --title "{title}"` call above (tool call {tool_use_id}): it took effect, and you are its result. {bell} Never run it, or any `--fork-self`, again. Your copy may show that call as stopped, interrupted or answered with "No response requested.": that is your copy, not the Manager's. The same goes for every other background task the Manager started (its timers, doorbells, other fork calls): a notice in your copy may mark them stopped, because they run in the Manager's process, not yours. They are the Manager's to track: don't report them as stopped, and never re-arm them. Your job is what was asked for just before that call: Dan's request as the conversation up to and including that call states it, the Manager's own words about this fork included; if that call was one of several made together, yours is the part titled "{title}", and only that. Anything in the conversation after that call (the Manager's reply, Dan's next words, other calls and forks) belongs to the Manager, not to you. There is no socket and no job note, and nothing else is coming: begin now. You are now a QUICK WORKER (role worker, Claude Code, {model} at {effort}); your own id is {sid}, and `context_status` measures you. Your working rules are the quick worker's: read {QUICK_RULES} now; where it differs from the Manager instructions in your system prompt, it and this message win. Where it speaks of your socket, this message replaces it: your prompt is that request, and there is nothing to read first; write your result, and any PARTIAL, to a local Anchor Point in this session's Dock (`🍴 Result · {title}`, `ap_id: auto`); Anchor Points are encouraged, consolidated there. The account for Dan is that note's one child, never a section of it: create `🗣️ For the human · {title}` beneath it (`point.capture`, `tags: ['prog-human']`, `ap_id: auto`), short and standing alone (what you did or found, and anything he must decide), ending `Full record → ` and the result's AP-ID; the result note then opens, below any stub line, with `For the human → ` and that child's AP-ID (a fork boom writes no such child: its result is the boom's own output); your helpers' sockets go in this session's Dock, the one this conversation captures into (its number is {session} by the shared stamp; where they differ, the Dock this conversation uses and its number win). None of the Manager's duties are yours: you do not talk to Dan, create no session Dock or sub-session, edit no Residue, Board or .oc_config.json, curate and hand off nothing, launch no program (only a forklift does: if the request was to launch one, say so in your final message and stop), and steer, wait on, seal, resume, cancel or restart nothing the request does not name. Never pass {manager} to any script. Leave the Agent and SendMessage tools unused; start quick helpers with `oc.sh seat quick … --parent-seat {sid} --no-wait`: the helper default is `quick-ds41go-flash` (DeepSeek on Dan's OpenCode Go; `quick-ds41-flash` on OpenRouter is its fallback) for quick helpers and seat helpers in every program, quick job, fork, forklift and Manager-direct job; `quick-haiku55-high` is the exception for company-facing programs Dan identifies (restricted programs carrying `rule:no_chinese`, because no Chinese model may run there), and Dan may change the default or name a different helper for a particular program. {cwd} is not your project: use absolute paths in the repository the request names. Below that line the result Anchor Point holds the outcome (done, partial or failed), what you did and found, the evidence, the files and commits, and anything the Manager must decide or do. End with a short final message, under 20,000 characters: its first line is the result's AP-ID, then `Worker: {sid} · fork of Manager-Session-{session} ({manager})`, then `For the human → ` and the child's AP-ID, then the outcome in a line; the account itself is not written again there. The doorbell prints that message; the Manager reads that child, quotes it to Dan and gives him its handle.'''

PINNED_FORKLIFT = '''You are a FORK (session {sid}) of {manager}, the Claude Manager conversation of Manager-Session-{session}, copied just after the call that started you. You are a fork of the Manager, doing one job for it. Everything above is that conversation, what Dan said and what the Manager read and did, and you hold it as your own. One difference survives the copy: Dan's own messages are his words, and what the Manager wrote about what he said, decided or wants is the Manager's reading. Before you write a decision, rule or requirement into a job, Brief, spec, gate or result as Dan's, find it in his own messages above and quote it; otherwise attribute it to the Manager, or to the report it came from. The call that created you is the `oc.sh seat quick --fork-self --forklift … --title "{title}"` call above (tool call {tool_use_id}): it took effect, and you are its result. {bell} Never run it, or any `--fork-self`, again. Your copy may show that call as stopped, interrupted or answered with "No response requested.": that is your copy, not the Manager's. The same goes for every other background task the Manager started (its timers, doorbells, other fork calls): a notice in your copy may mark them stopped, because they run in the Manager's process, not yours. They are the Manager's to track: don't report them as stopped, and never re-arm them. You are now the Manager's FORKLIFT: a quick worker that prepares and launches, for the Manager, the one program asked for just before that call, as the conversation up to and including that call states it (Dan's request, his go and the decisions made with him, the Manager's own words about this forklift included); if that call was one of several made together, yours is the one titled "{title}". Anything in the conversation after that call (the Manager's reply, Dan's next words, other calls and forks) belongs to the Manager, not to you. There is no socket and no job note, and nothing else is coming: begin now. You run as role worker, Claude Code, {model} at {effort}; your own id is {sid}, and `context_status` measures you. Your working rules are the quick worker's: read {QUICK_RULES} now; where it differs from the Manager instructions in your system prompt, it and this message win, except that you are the Manager for this one job: the Program Interface's Manager obligations bind you for that one seed, and you follow the Manager's launch doctrine (⚡ QUICK PROGRAM [ap:XUWU84] *For the Manager* for a quick program; the seeding reads for a full one), reusing what this conversation already holds. Quickly do every preparatory check a Manager would before launching: quota on every subscription (`oc.sh usage`), network / modem trouble, Claude host and OpenCode health, running programs that touch the same repository or files, the Project Maps, Residue and the Board for conflicts or anything urgent. These are quick reads in your own background time, reusing what the conversation holds, then launch. A real blocker means do not launch: end at once with the reason so the doorbell rings. Minor issues and soft signals are not a launch gate; mention them in your final message. Where the rules speak of your socket, this message replaces it: your prompt is that request; your result is your final message; your helpers' sockets go in this session's Dock. You write the program's own records (a quick program's job note; a full program's root, SkyView, StageConfiguration, Brief and Board row) exactly as the Manager would, under this session's Dock, the one this conversation captures into, with that session's number (it is {session} by the shared stamp; where they differ, the Dock this conversation uses and its number win). New Anchor Points beyond those records are allowed, slightly discouraged but encouraged when of clear value: only local Anchor Points in this session's Dock. Each opens with `Created by forklift "{title}" ({sid}).` so curation picks it up; list every Anchor Point you create in your final message. Edit no other existing Anchor Point: your writes remain your own program's records and its one Board-row insert. Residue, curation, steering other programs and the rest of the Board stay the primary Manager's. Launch exactly that program, once, in the foreground: `oc.sh quick … --parent "‹that Dock›" --session ‹its number›` (Bash `timeout` 300000), or, for a full program, its seed under that Dock, `oc.sh preflight`, then `oc.sh launch … --seeded`. Skip QUICK PROGRAM's background launch and its doorbell step: you answer no one, and the Manager's call is the doorbell. A quick program's `oc.sh quick` adds its own Board row. For a full program, once it is launched, add its Board row yourself: one `node.edit` search/replace into `## Programs` of the Board ([ap:QHUADA]), never a whole-note write. Write nothing else to the Board, and nothing to Residue or .oc_config.json; wait on, steer and ring nothing. If a decision only Dan can make is missing, stop before the launch and ask it in your final message, with your recommendation; if a launch is refused or its outcome is uncertain, report it and never run it again. You do not talk to Dan, curate, or create a session Dock or sub-session. Never pass {manager} to any script. Leave the Agent and SendMessage tools unused; start quick helpers with `oc.sh seat quick … --parent-seat {sid} --no-wait`: the helper default is `quick-ds41go-flash` (DeepSeek on Dan's OpenCode Go; `quick-ds41-flash` on OpenRouter is its fallback) for quick helpers and seat helpers in every program, quick job, fork, forklift and Manager-direct job; `quick-haiku55-high` is the exception for company-facing programs Dan identifies (restricted programs carrying `rule:no_chinese`, because no Chinese model may run there), and Dan may change the default or name a different helper for a particular program. {cwd} is not your project. End with your result as your final message, whole and under 20,000 characters: its first line `Worker: {sid} · forklift of Manager-Session-{session} ({manager})`, then the program root, its job or Brief, the worker and Conductor ids, the launch line, whether the full program's Board row landed, every Anchor Point you created, minor issues and the choices you made, or the question for Dan.'''


# Independently pin the helper-order replacement while preserving every other
# byte in the existing full-note fixtures.
OLD_HELPER_FALLBACK = (
    "(DeepSeek on Dan's OpenCode Go; `quick-ds41-flash` on OpenRouter is its fallback) for quick helpers and "
    "seat helpers in every program, quick job, fork, forklift and Manager-direct job; "
)
PINNED_HELPER_POOLS = (
    "(DeepSeek on Dan's OpenCode Go), then `quick-ds41ollama-flash` (Ollama Cloud Max), "
    "`quick-ds41cmdcode-flash` (Command Code GOAT), `quick-ds41opendesign-flash` (Open Design Go Max), "
    "then `quick-ds41-flash` on OpenRouter and CAST's remaining outage fallbacks [ap:DDXU5A]. "
    "Each step is for an outage or provider refusal only, including a later provider error, on the same socket. "
    "This applies to quick helpers and seat helpers in every program, quick job, fork, forklift and Manager-direct job; "
)
assert PINNED_QUICK.count(OLD_HELPER_FALLBACK) == PINNED_FORKLIFT.count(OLD_HELPER_FALLBACK) == 1
PINNED_QUICK = PINNED_QUICK.replace(OLD_HELPER_FALLBACK, PINNED_HELPER_POOLS)
PINNED_FORKLIFT = PINNED_FORKLIFT.replace(OLD_HELPER_FALLBACK, PINNED_HELPER_POOLS)

# Independently pinned routing addition; the old full-note fixtures above also pin every unchanged byte.
PINNED_FORK_ROUTING = (
    "Before you launch or edit code/shared documentation, read 🚦 PARALLEL PROGRAMS [ap:8TRTVQ] and route by it. "
    "Before deciding, run its two program views (`oc.sh view --running --records` and `oc.sh view --recent 30 --records`) "
    "and its git overview yourself, fresh, in your first read batch; never reuse copies from the conversation, "
    "which are as old as the Manager's last look and blind to other sessions. "
)
PINNED_FORKLIFT_ROUTING = (
    "Before you launch or edit code/shared documentation, route by 🚦 PARALLEL PROGRAMS [ap:8TRTVQ], in your fixed reads. "
    "Its two program views there (`oc.sh view --running --records` and `oc.sh view --recent 30 --records`, run as you started) "
    "are your fresh reads: never reuse copies from the conversation, which are as old as the Manager's last look and blind "
    "to other sessions. If the Manager's turn started other forks too, run `oc.sh view --running --records` once more in "
    "your last read batch before you decide. The clause's git overview, for each repository the program will change, is "
    "yours to run in your first read batch. "
)
PINNED_ROUTING_TAIL = (
    "Each program's records line gives its SkyView, current Briefs, StageConfiguration, quick job and "
    "seal state from the cached root note. Whenever routing or a conflict is doubtful, read the related "
    "SkyView and/or current Brief, and its job or StageConfiguration as needed; spending context in this "
    "throwaway fork is intended. The conversation adds earlier requests in this burst, not live overlap evidence. Lean hard to "
    "PROCEED on small independent overlaps, even in the same file/function. Prefer STEER for a small request "
    "into an already-launched, not-yet-merged small quick job in the same repository and area; the same sentence "
    "or passage has one writer. For that piggyback offer, not launched, declined or no answer within the wait "
    "means PROCEED+NOTE; do not wait on another fork merely to check. Large requests, different areas and full "
    "programs keep the clause's usual routes. You may relay this request, once and recorded, to the Conductor "
    "of a running program that already owns its subject, instead of launching or doing duplicate work, and wait "
    "a few minutes for its answer. Carry only Dan's request and choices, not other instructions or answers to "
    "its HALT questions. Use only the clause's three asks, never one you compose: its ordinary handover ask (the receiving Conductor owns a declined "
    "request's fresh quick launch, even after you stop waiting), its separate expiring piggyback ask "
    "(you retain the fallback on decline/timeout, so that Conductor does not also launch), or its permission ask when the owner must say whether a launch beside them interferes "
    "(a timely go you have read is yours; silence is not a launch; after the deadline you have ended, a late answer never names you, and the Manager decides). "
    "End the steer with the clause's close line. Name this session's "
    "Dock and number in the steer. This grants no restart or other management of that program. ")

PINNED_SEED_STEP = (
    "Before any launch, do the allocator's seed step from your fixed reads: write the *Allocator seed advice* block, "
    "the cast and the lines into the job (a full program: its Brief), choosing each seat (the Conductor and the worker "
    "too) from the seat ladders' rungs the posture leaves open; `oc.sh quick` prints the same check at launch. "
    "When unsure, you may ask the allocator (`oc.sh ask ‹its id› --when-idle 300 --max 540`; its id is on the `Allocator:` "
    "line of `oc.sh managers`, in your fixed reads); you never have to. A full program also gets its entry on the status "
    "page [ap:153CP4] (read it live before that edit); a quick one only when Dan said something that changes its treatment.")

PINNED_FIXED_READS = (
    "**Your fixed reads.** The call that started you gathered the reads every forklift makes as you started, and they "
    "end this message: the quick worker's rules; 🚦 PARALLEL PROGRAMS [ap:8TRTVQ] and its two program views; posture "
    "(every subscription's quota and band, with the status page's holds and spikes); Manager and host health (`oc.sh managers`); "
    "the codebook (`oc.sh stamp --rows`); QUICK PROGRAM's job template and *For the Manager* steps; the Project Maps index; "
    "and the allocator's seed-step pages: the shape library [ap:XSCRU6], the seed-advice rules (§P5a of [ap:51IP7G]) "
    "and the seat ladders [ap:UM3CSW]. They are a Manager's preparatory checks, run fresh: don't run them again except "
    "where this message says to. An item marked not gathered is yours to read in your first batch; an item cut for size "
    "names where its rest is, to read only if this job needs it. Items not gathered, or meters reading stale, are how "
    "network or host trouble shows. Residue and the Board are as this conversation holds them."
)
LIFT_PLAN_INTRO = ("Your fixed reads, at the end of this message, are already in hand: for everything else, "
                   "the worker clause PLAN, THEN READ [ap:XQTZIQ] applies, and you make the reads yourself. ")
FORK_PLAN_INTRO = ("For everything you read, the worker clause PLAN, THEN READ [ap:XQTZIQ] applies, "
                   "and you make the reads yourself. ")
PACKET_TEXT = "===== FIXED READS · fake =====\nFake live reads\n===== END OF FIXED READS ====="
PACKET_LABEL = "fake · 81 B · ok 1 · cut — · missing —"
PINNED_REPORT_CALL = (
    "In one Bash call, write both UTF-8 files in project scratch and run "
    '`oc.sh seat report --receipt "[ap:RECEIPT]" --title "‹title›" '
    '--human-file ‹human file› --report-file ‹report file›`. The command captures the one '
    "`🗣️ For the human` child titled for this fork (`prog-human`, `ap_id: auto`, no `Created by` line), adds "
    "its `Full record →` backlink, and appends the report below the receipt's stub with the child's AP-ID "
    "filled in. End with exactly the command's output, under 20,000 characters: the receipt's AP-ID first, "
    "then the report starting with ROUTE. The doorbell prints that message. "
)


def note(*, forklift=False, bell="done"):
    return oc_seat.manager_fork_prompt(sid=NEW, manager=MGR, session="219", model="claude-opus-5-5", effort="max",
                                       cwd="/mnt/e/x/manager-sessions", title="X", tool_use_id="toolu_1",
                                       forklift=forklift, bell=bell)


@pytest.mark.parametrize("forklift", [False, True])
def test_the_opening_note_begins_with_the_fork_sentence_every_reader_keys_on(forklift):
    text = note(forklift=forklift)
    assert text.startswith(f"You are a FORK (session {NEW}) of {MGR}, ")
    assert oc_claude_usage.FORK_MESSAGE.match(text).groups() == (NEW[3:], MGR[3:])
    steps = [{"k": "user", "text": "Dan: fork yourself"}, {"k": "assistant", "text": "copied"},
             {"k": "user", "text": text}, {"k": "assistant", "text": "own work"}]
    assert oc_telemetry.own_steps({"sid": NEW}, steps) == steps[2:]
    assert oc_telemetry.own_steps({"sid": MGR}, steps) == steps


@pytest.mark.parametrize("forklift", [False, True])
def test_the_opening_note_says_what_the_fork_is_and_is_not(forklift):
    text = note(forklift=forklift)
    for words in ("You are a fork of the Manager, doing one job for it.", "Manager-Session-219", "(tool call toolu_1)",
                  "Never run it, or any `--fork-self`, again.", "There is no socket and no job note",
                  "your result is your receipt and your final message" if forklift else "write your result, and any PARTIAL, to a local Anchor Point",
                  f"({oc_seat.QUICK_RULES},", "you do not talk to Dan" if not forklift else "You do not talk to Dan",
                  f"Never pass {MGR} to any script.", "Leave the Agent and SendMessage tools unused",
                  f"--parent-seat {NEW} --no-wait", "/mnt/e/x/manager-sessions is not your project",
                  "anything" if not forklift else "the Program Interface's Manager obligations"):
        assert words in text, words
    assert ("launch no program" in text) is not forklift
    assert "You are no longer the Manager" not in text
    if forklift:
        for words in ("you are the Manager for this one job", "every subscription's quota and band",
                      "network or host trouble", "Manager and host health", "the Project Maps index",
                      "Residue and the Board", "A real blocker means do not launch",
                      "Minor issues and soft signals are not a launch gate", "only local Anchor Points",
                      "slightly discouraged but encouraged when of clear value",
                      f'Created by forklift "X" ({NEW}).', "your receipt is one of them and lists the others",
                      "Edit no other existing Anchor Point", "its one Board-row insert", "🚜 Forklift · X", "ap_id: auto",
                      "whatever your route", "STEERED, WAITING, ASK DAN, refused or blocked",
                      "write your receipt and end at once", "the receipt's AP-ID first",
                      "The Manager reads the receipt"):
            assert words in text
    else:
        for words in ("🍴 Result · X", "ap_id: auto", "Anchor Points are encouraged, consolidated there",
                      "the receipt's AP-ID first", "The Manager quotes and links the child to Dan"):
            assert words in text


@pytest.mark.parametrize("forklift", [False, True])
def test_both_kinds_lead_the_final_message_with_the_ap_id_then_route_then_the_worker_line(forklift):
    """One first-lines order for both kinds, as PARALLEL PROGRAMS puts ROUTE right after the first line: the AP-ID
    (a fork's 🍴 Result, a forklift's 🚜 receipt), the ROUTE line and comparison, the Worker line; a forklift's
    Purpose follows that line. The shared command builds the final message from the report."""
    text = note(forklift=forklift)
    assert "the receipt's AP-ID first, then the report starting with ROUTE" in text
    report = text[text.index("report file starts with"):text.index("In one Bash call, write both UTF-8 files")]
    if forklift:
        marks = ("ROUTE line and one-sentence comparison", f"`Worker: {NEW} · forklift of Manager-Session-219",
                 "the same Purpose paragraph", "only `For the human →`", "the program root")
    else:
        marks = ("ROUTE line and one-sentence comparison", f"`Worker: {NEW} · fork of Manager-Session-219",
                 "only `For the human →`", "the outcome")
    at = [report.index(m) for m in marks]
    assert at == sorted(at)
    assert "first line `Worker:" not in text and "fixed first line" not in text


@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("bell", list(BELLS))
def test_every_opening_note_is_pinned_word_for_word_without_a_socket(forklift, bell):
    text = note(forklift=forklift, bell=bell)
    template = PINNED_FORKLIFT if forklift else PINNED_QUICK
    changes = (
        (
            ("never re-arm them. You are now", "never re-arm them.\n\nYou are now"),
            ("read {QUICK_RULES} now; where it differs from the Manager instructions in your system prompt, it",
             "({QUICK_RULES}, the first of your fixed reads at the end of this message); where they differ from the "
             "Manager instructions in your system prompt, they"),
            ("the quick worker's: (", "the quick worker's ("),
            ("for a quick program; the seeding reads for a full one), reusing what this conversation already holds. "
             "Quickly do every preparatory check a Manager would before launching: quota on every subscription "
             "(`oc.sh usage`), network / modem trouble, Claude host and OpenCode health, running programs that touch "
             "the same repository or files, the Project Maps, Residue and the Board for conflicts or anything urgent. "
             "These are quick reads in your own background time, reusing what the conversation holds, then launch.",
             "for a quick program, also in your fixed reads; the seeding reads for a full one). "
             "Reuse doctrine and material already read, not live overlap observations.\n\n" + PINNED_FIXED_READS +
             "\n\n" + LIFT_PLAN_INTRO + "{PLAN_THEN_READ}\n\n" +
             (PINNED_FORKLIFT_ROUTING + PINNED_ROUTING_TAIL).rstrip() + "\n\n" + PINNED_SEED_STEP),
            ("final message. Where the rules speak", "final message.\n\nWhere the rules speak"),
            ("and its one Board-row insert. Residue, curation, steering other programs and the rest of the Board stay "
             "the primary Manager's. Launch exactly that program, once, in the foreground:",
             "and its one Board-row insert, plus the clause's one recorded relay of this request. Residue, curation, "
             "other steering and the rest of the Board stay the primary Manager's. If the route calls for a launch, "
             "launch exactly that program, once, in the foreground. For a quick program, write its job file and launch it "
             "in one Bash call (a quoted heredoc into "
             "`/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/jobs/quick-‹slug›.md`, "
             "then the launch on that file):"),
            ("; wait on, steer and ring nothing. If a decision only Dan can make is missing",
             "; apart from the clause's recorded relay and brief wait for its answer, wait on, steer and ring nothing. "
             "If a decision only Dan can make is missing"),
            ("({manager})`, then the program root",
             "({manager})`, then the clause's ROUTE line and one-sentence comparison, then the program root"),
            ("or the question for Dan.",
             "or the steer receipt, named wait event or question for Dan. STEERED, WAITING or ASK DAN with no launch "
             "ends cleanly; the Manager relays the outcome in one line without redoing your reconnaissance or discussing exit codes."),
        ) if forklift else (
            ("the quick worker's: read {QUICK_RULES} now; where it differs from the Manager instructions in your "
             "system prompt, it and this message win. Where it speaks of your socket, this message replaces it: "
             "your prompt is that request, and there is nothing to read first;",
             "the quick worker's ({QUICK_RULES}, in your fixed reads at the end of this message); where they differ "
             "from the Manager instructions in your system prompt, they and this message win. " + FORK_PLAN_INTRO +
             "{PLAN_THEN_READ} Where the rules speak of your socket, this message replaces it: your prompt is "
             "that request, and there is no note to read first;"),
            ("and steer, wait on, seal, resume, cancel or restart nothing the request does not name. Never pass",
             "and otherwise steer, wait on, seal, resume, cancel or restart nothing the request does not name. " +
             PINNED_FORK_ROUTING + PINNED_ROUTING_TAIL +
             "For you, PROCEED means doing your assigned job, not launching a program. Never pass"),
        )
    )
    for old, new in changes:
        assert template.count(old) == 1
        template = template.replace(old, new, 1)
    if forklift:
        card_changes = (
            ('records and its one Board-row insert, plus', "records, its status-page entry when the seed step calls "
             "for one and, for a full program, its one Board-row insert, plus"),
            ('--session ‹its number›` (Bash', '--session ‹its number› --row ‹CODE› --purpose "…"` (Bash'),
            ('`timeout` 300000), or, for a full program,', "`timeout` 300000; --row is the job's codebook row, e.g. "
             'RESEARCH.measure or IMPL.primary, every code in your fixed reads). For a full program:'),
            ('`oc.sh launch … --seeded`. Skip', '`oc.sh launch … --seeded --purpose "…"`. A good Purpose says for Dan what the program '
             'is for, why he wants it, his words where they carry it and what he said he would do with the result: one paragraph, two at most. '
             'Write that paragraph once into `--purpose` and repeat it in your final message immediately after the fixed '
             'first line `Worker: … · forklift of …`. Skip'),
            ("A quick program's `oc.sh quick` adds its own Board row.", "A quick program's `oc.sh quick` writes its own card, not a Board row."),
            ("({manager})`, then the clause's ROUTE", "({manager})`, then the same Purpose paragraph, then the clause's ROUTE"),
        )
        receipt_changes = (
            ("do not launch: end at once", "do not launch: write your receipt and end at once"),
            ("your result is your final message;", "your result is your receipt and your final message (both below);"),
            ("so curation picks it up; list every Anchor Point you create in your final message.",
             "so curation picks it up; your receipt is one of them and lists the others."),
            ("repeat it in your final message immediately after the fixed first line `Worker:",
             "repeat it in your receipt and your final message immediately after the line `Worker:"),
            ("is not your project. End with your result as your final message, whole and under 20,000 characters: its "
             "first line `Worker: {sid} · forklift of Manager-Session-{session} ({manager})`, then the same Purpose "
             "paragraph, then the clause's ROUTE line and one-sentence comparison, then the program root",
             "is not your project.\n\nAt the end, whatever your route (launched, PROCEED or PROCEED+NOTE, STEERED, "
             "WAITING, ASK DAN, refused or blocked), write your receipt: one local Anchor Point in this session's Dock, "
             '`🚜 Forklift · {title}` (`ap_id: auto`), creating its stub first: `Created by forklift "{title}" ({sid}).`. '
             "The report file starts with the clause's ROUTE line and one-sentence comparison, then "
             "`Worker: {sid} · forklift of Manager-Session-{session} ({manager})`, then the same Purpose paragraph, "
             "then a line containing only `For the human →`, then the program root"),
            ("every Anchor Point you created, minor", "every other Anchor Point you created, minor"),
            ("question for Dan. STEERED",
             "question for Dan. The separate human file is short and stands alone: what you launched or why you did "
             "not, the choices you made for Dan, your answer to anything he asked and anything he must decide. "
             + PINNED_REPORT_CALL + "The Manager reads the receipt and quotes and links the child to Dan. STEERED"),
        )
        for old, new in card_changes + receipt_changes:
            assert template.count(old) == 1
            template = template.replace(old, new, 1)
        if bell == "auto":
            old = "named wait event or question for Dan. The separate human file"
            assert template.count(old) == 1
            template = template.replace(old, "named wait event or question for Dan, and last your RING line (below). "
                                        "The separate human file", 1) + PINNED_RING_LINE
    else:
        start = template.index("`🍴 Result · {title}`")
        end = template.index("your helpers' sockets", start)
        template = (template[:start] + '`🍴 Result · {title}`, `ap_id: auto`), creating its stub first: '
                    '`Created by quick fork worker "{title}" ({sid}).`; Anchor Points are encouraged, consolidated there. '
                    + template[end:])
        template = template[:template.index("Below that line the result Anchor Point")] + (
            "Your report file starts with the clause's ROUTE line and one-sentence comparison, then "
            "`Worker: {sid} · fork of Manager-Session-{session} ({manager})`, then a line containing only "
            "`For the human →`, then the outcome (done, partial or failed), evidence, files and commits, and anything "
            "the Manager must decide or do. The separate human file is short and stands alone: what you did or found, "
            "and anything Dan must decide. " + PINNED_REPORT_CALL +
            "The Manager quotes and links the child to Dan. A fork boom instead appends the boom's own final output "
            "byte for byte (`node.append_note` with `text_file`), with no human child; end with its Result AP-ID, "
            "ROUTE, Worker line and outcome in a line.")
    expected = template.format(sid=NEW, manager=MGR, session="219", model="claude-opus-5-5", effort="max",
                               cwd="/mnt/e/x/manager-sessions", title="X", tool_use_id="toolu_1",
                               QUICK_RULES=oc_seat.QUICK_RULES, PLAN_THEN_READ=oc_seat.PLAN_THEN_READ, bell=BELLS[bell])
    assert text == expected
    assert text.startswith(f"You are a FORK (session {NEW}) of {MGR}, ")
    for forbidden in ("{socket}", "[ap:JOB]", "Your job is the note of", "## Result", "## PARTIAL"):
        assert forbidden not in text
    source = inspect.getsource(oc_seat.manager_fork_prompt)
    for forbidden in ('Your job is the note of', 'mode="socket"'):
        assert forbidden not in source and forbidden not in text  # DoD 9 scoped by [ap:6VFMYB]


@pytest.mark.parametrize("forklift", [False, True])
def test_overlap_routing_reads_live_and_has_only_the_recorded_request_exception(forklift):
    text = note(forklift=forklift)
    assert (PINNED_FORKLIFT_ROUTING if forklift else PINNED_FORK_ROUTING) + PINNED_ROUTING_TAIL.rstrip() in text
    assert "reusing what the conversation holds" not in text
    for words in ("[ap:8TRTVQ]", "oc.sh view --running --records", "oc.sh view --recent 30 --records",
                  "in your first read batch",
                  "records line gives its SkyView", "current Briefs, StageConfiguration, quick job", "seal state from the cached root note",
                  "Whenever routing or a conflict is doubtful", "SkyView and/or current Brief", "throwaway fork is intended",
                  "blind to other sessions", "Lean hard to PROCEED", "Prefer STEER for a small request",
                  "already-launched, not-yet-merged small quick job", "or passage has one writer",
                  "do not wait on another fork merely to check", "once and recorded", "its HALT questions",
                  "ordinary handover ask", "separate expiring piggyback ask", "does not also launch",
                  "ROUTE line and one-sentence comparison"):
        assert words in text
    if forklift:
        assert "If the route calls for a launch, launch exactly that program, once" in text
        assert "STEERED, WAITING or ASK DAN with no launch ends cleanly" in text


def test_fork_messages_plan_once_and_only_the_forklift_describes_the_full_packet():
    forklift, fork = note(forklift=True), note()
    assert forklift.split("\n\n")[2:4] == [
        PINNED_FIXED_READS, LIFT_PLAN_INTRO + oc_seat.PLAN_THEN_READ,
    ]
    assert PINNED_SEED_STEP in forklift
    assert "your writes remain your own program's records, its status-page entry" in forklift
    assert FORK_PLAN_INTRO + oc_seat.PLAN_THEN_READ in fork and PINNED_FIXED_READS not in fork
    for text in (forklift, fork):
        assert text.count(oc_seat.PLAN_THEN_READ) == 1
        assert "Dan's decisions" not in text
        for dropped in ("oc.sh view --records", "Quickly do every preparatory check",
                        f"read {oc_seat.QUICK_RULES} now", "reading it live because your copy",
                        "every code: `oc.sh stamp --rows`"):
            assert dropped not in text


# ------------------------------------------------------------------------------------ proof

@pytest.mark.parametrize("equals", [False, True])
@pytest.mark.parametrize("title", [TITLE, "recon: is 'scout' ambiguous (no edits)"])
def test_a_background_one_call_is_proved_by_its_title(tmp_path, equals, title):
    path = write(tmp_path / "m.jsonl", one_call_manager((call_cmd(title, equals=equals) + " | tail -n 5", "toolu_1")))
    assert proof(path, title) == ("call-entry-1", "toolu_1", True)
    path = write(tmp_path / "f.jsonl", one_call_manager(background=None))
    assert proof(path) == ("call-entry-1", "toolu_1", False)


def test_a_subagent_sidechain_agent_prompt_or_request_blob_never_proves_the_call(tmp_path):
    sub = tmp_path / "m" / "subagents"
    sub.mkdir(parents=True)
    write(sub / "agent-1.jsonl", [entry("assistant", [bash(call_cmd(), "s1")], sidechain=True)])
    base = one_call_manager()[:3]
    cases = {"subagent file": base,
             "sidechain line": base + [entry("assistant", [bash(call_cmd(), "s2")], sidechain=True)],
             "Agent prompt": base + [entry("assistant", [{"type": "tool_use", "id": "a1", "name": "Agent", "input": {
                 "subagent_type": "manager-quick", "prompt": call_cmd()}}])],
             "request blob": base + [{"type": "api-request-blob", "uuid": "b1", "isSidechain": False, "message": {
                 "role": "assistant", "content": [bash(call_cmd(), "b1")]}}]}
    for entries in cases.values():
        with pytest.raises(SystemExit, match=r"no Bash call holding `--fork-self` and exactly this title.*Nothing started"):
            proof(write(tmp_path / "m.jsonl", entries))


def test_the_newest_of_two_matching_calls_is_chosen(tmp_path):
    path = write(tmp_path / "m.jsonl", one_call_manager((call_cmd(), "toolu_1"), (call_cmd(), "toolu_2")))
    assert proof(path)[:2] == ("call-entry-2", "toolu_2")


def test_a_late_flush_is_found_on_a_later_poll(tmp_path):
    entries = one_call_manager()
    path = write(tmp_path / "m.jsonl", entries[:-1])
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            write(Path(path), entries)
    assert proof(path, budget=5, sleep=sleep) == ("call-entry-1", "toolu_1", True)
    assert sleeps == [oc_seat.FORK_CALL_POLL_S] * 2


def test_a_tail_with_no_main_chain_tool_call_is_refused_at_once(tmp_path):
    path = write(tmp_path / "m.jsonl", [entry("user", "hi"), entry("assistant", [{"type": "text", "text": "Hi."}])])
    with pytest.raises(SystemExit, match="not in the form this script reads.*Nothing started"):
        proof(path, budget=120, sleep=lambda s: pytest.fail("polled"))
    with pytest.raises(SystemExit, match="transcript is not on disk"):
        proof(str(tmp_path / "missing.jsonl"))


def test_the_check_widens_its_window_past_a_large_sibling_result(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_seat, "FORK_TAIL_WINDOWS", (200, 1 << 20))
    path = write(tmp_path / "m.jsonl", one_call_manager() + [entry("user", [answer("sibling", "x" * 5000)])])
    assert proof(path) == ("call-entry-1", "toolu_1", True)


def test_a_call_that_already_made_a_fork_is_skipped_so_two_identical_calls_are_two_calls(tmp_path):
    entries = one_call_manager((call_cmd(), "toolu_1"), (call_cmd(), "toolu_2"))
    path = write(tmp_path / "m.jsonl", entries)
    reads = []

    def claimed():
        reads.append(1)
        return {"toolu_2"}
    assert proof(path, claimed=claimed)[:2] == ("call-entry-1", "toolu_1")
    assert len(reads) == 1
    later = entry("assistant", [bash(call_cmd(), "toolu_3")], mid="msg_2", uid="call-entry-3")
    sleeps = []

    def sleep(_):
        sleeps.append(1)
        if len(sleeps) == 3:
            write(Path(path), entries + [later])
    assert proof(path, budget=5, sleep=sleep, claimed=lambda: {"toolu_1", "toolu_2"})[:2] == ("call-entry-3", "toolu_3")
    with pytest.raises(SystemExit, match="already made a fork"):
        proof(path, claimed=lambda: {"toolu_1", "toolu_2", "toolu_3"})


def test_a_matching_call_from_before_this_process_is_ignored(tmp_path):
    old = {**one_call_manager()[-1], "timestamp": iso(oc_seat.FORK_CALL_MAX_AGE_S + 60)}
    path = write(tmp_path / "m.jsonl", one_call_manager()[:3] + [old])
    with pytest.raises(SystemExit, match="no Bash call holding"):
        proof(path)
    fresh = {**one_call_manager()[-1], "timestamp": iso(1), "uuid": "call-entry-new"}
    assert proof(write(Path(path), one_call_manager()[:3] + [old, fresh]))[0] == "call-entry-new"
    for stamp in (None, "not-a-timestamp"):
        undated = {**old, "timestamp": stamp}
        assert proof(write(Path(path), one_call_manager()[:3] + [undated]))[0] == old["uuid"]


@pytest.mark.parametrize("have,want", [("fix", "fix the parser"), ("fix the parser", "fix")])
def test_a_title_never_matches_a_substring_either_way(tmp_path, have, want):
    with pytest.raises(SystemExit, match="no Bash call holding"):
        proof(write(tmp_path / "m.jsonl", one_call_manager((call_cmd(have), "t1"))), want)


@pytest.mark.parametrize("command,title", [('oc.sh quick --title "Fix X"', TITLE),
                                         ('oc.sh quick --title "read --fork-self docs"', "read --fork-self docs")])
def test_the_fork_flag_must_be_a_word_not_a_title_fragment(tmp_path, command, title):
    with pytest.raises(SystemExit, match="no Bash call holding"):
        proof(write(tmp_path / "m.jsonl", one_call_manager((command, "t1"))), title)


@pytest.mark.parametrize("forklift", [False, True])
def test_the_forklift_kind_must_agree_on_both_sides(tmp_path, forklift):
    with pytest.raises(SystemExit, match="no Bash call holding"):
        proof(write(tmp_path / "m.jsonl", one_call_manager((call_cmd(forklift=not forklift), "t1"))), forklift=forklift)


def test_an_unsplittable_command_never_matches_and_is_not_an_error(tmp_path):
    with pytest.raises(SystemExit, match="no Bash call holding.*Nothing started"):
        proof(write(tmp_path / "m.jsonl", one_call_manager((call_cmd() + ' "unclosed', "t1"))))


def subcall(path, *, ago=0, timestamp=None):
    folder = Path(path).with_suffix("") / "subagents"
    folder.mkdir(parents=True, exist_ok=True)
    sub = entry("assistant", [bash(call_cmd(), "sub1")], uid="sub-entry", sidechain=True,
                timestamp=iso(ago) if timestamp is None else timestamp)
    write(folder / "agent-x.jsonl", [sub])


def test_the_subagent_guard_refuses_an_older_unclaimed_manager_call_but_not_a_newer_one(tmp_path):
    calls = one_call_manager()
    calls[-1]["timestamp"] = iso(60)
    path = write(tmp_path / "m.jsonl", calls + [entry("user", [answer("toolu_1", "refused")])])
    subcall(path, ago=1)
    with pytest.raises(SystemExit, match="a subagent of this Manager made this call.*Nothing started"):
        proof(path)
    calls[-1]["timestamp"] = iso(0)
    assert proof(write(Path(path), calls)) == ("call-entry-1", "toolu_1", True)


@pytest.mark.parametrize("which", ["main missing", "sub missing", "sub invalid"])
def test_the_subagent_guard_refuses_incomparable_entry_times(tmp_path, which):
    calls = one_call_manager()
    if which == "main missing":
        calls[-1].pop("timestamp")
    path = write(tmp_path / "m.jsonl", calls)
    subcall(path)
    subpath = Path(path).with_suffix("") / "subagents" / "agent-x.jsonl"
    if which != "main missing":
        sub = json.loads(subpath.read_text())
        sub["timestamp"] = None if which == "sub missing" else "unparseable"
        write(subpath, [sub])
    with pytest.raises(SystemExit, match="a subagent of this Manager made this call"):
        proof(path)


@pytest.mark.parametrize("tool", ["Agent", "Task"])
def test_the_tripwire_refuses_a_subagent_call_without_its_folder(tmp_path, tool):
    calls = one_call_manager()
    calls.insert(1, entry("assistant", [{"type": "tool_use", "id": "a1", "name": tool, "input": {"prompt": "x"}}]))
    with pytest.raises(SystemExit, match="the subagent transcripts are not where this script reads them.*Nothing started"):
        proof(write(tmp_path / "m.jsonl", calls))


def test_no_subagents_folder_and_no_agent_call_is_proved_even_after_taskstop(tmp_path):
    calls = one_call_manager()
    assert proof(write(tmp_path / "m.jsonl", calls)) == ("call-entry-1", "toolu_1", True)
    calls.insert(1, entry("assistant", [{"type": "tool_use", "id": "stop", "name": "TaskStop", "input": {}}]))  # R1
    assert proof(write(tmp_path / "m.jsonl", calls)) == ("call-entry-1", "toolu_1", True)


def test_a_read_error_mid_poll_is_a_named_refusal_not_a_traceback(tmp_path, monkeypatch):
    path = write(tmp_path / "m.jsonl", one_call_manager()[:-1])
    original, reads = Path.open, []

    def open_(self, *a, **k):
        if str(self) == path:
            reads.append(1)
            if len(reads) == 2:
                raise PermissionError("fixture read denied")
        return original(self, *a, **k)
    monkeypatch.setattr(Path, "open", open_)
    with pytest.raises(SystemExit, match="the Manager's transcript could not be read.*fixture read denied.*Nothing started"):
        proof(path)
    assert len(reads) == 2


def test_a_subagent_read_error_is_also_a_named_refusal(tmp_path, monkeypatch):
    path = write(tmp_path / "m.jsonl", one_call_manager())
    subcall(path, ago=10)
    original = Path.open

    def open_(self, *a, **k):
        if self.name == "agent-x.jsonl":
            raise PermissionError("subagent read denied")
        return original(self, *a, **k)
    monkeypatch.setattr(Path, "open", open_)
    with pytest.raises(SystemExit, match="the Manager's transcript could not be read.*subagent read denied.*Nothing started"):
        proof(path)


def test_the_settle_waits_for_the_retrys_own_foreground_entry_on_the_third_poll(tmp_path):
    old = {**one_call_manager()[-1], "timestamp": iso(60)}
    new = entry("assistant", [bash(call_cmd(), "retry", background=False)], uid="retry-entry")
    path = write(tmp_path / "m.jsonl", [old])
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 2:
            write(Path(path), [old, new])
    assert proof(path, budget=120, sleep=sleep) == ("retry-entry", "retry", False)
    assert sleeps == [0.25, 0.25]


@pytest.mark.parametrize("stamp", [iso(60), None])
def test_the_settle_uses_the_older_or_undated_match_after_five_seconds(tmp_path, stamp):
    old = {**one_call_manager()[-1], "timestamp": stamp}
    clock = Clock()
    assert proof(write(tmp_path / "m.jsonl", [old]), budget=120, clock=clock) == ("call-entry-1", "toolu_1", True)
    assert clock.t == 5


def test_the_settle_never_exceeds_the_proofs_remaining_budget(tmp_path):
    old = {**one_call_manager()[-1], "timestamp": iso(60)}
    clock = Clock()
    assert proof(write(tmp_path / "m.jsonl", [old]), budget=0.5, clock=clock)[1] == "toolu_1"
    assert clock.t == 0.5


def test_a_fresh_entry_is_proved_on_the_first_poll_without_settling(tmp_path):
    fresh = {**one_call_manager()[-1], "timestamp": iso(1)}
    assert proof(write(tmp_path / "m.jsonl", [fresh]), budget=120,
                 sleep=lambda s: pytest.fail("a fresh match settled"))[1] == "toolu_1"


def test_a_subagent_entry_appearing_during_the_settle_is_guarded(tmp_path):
    old = {**one_call_manager()[-1], "timestamp": iso(60)}
    path = write(tmp_path / "m.jsonl", [old])
    clock = Clock()

    def sleep(s):
        if clock.t == 0.5:
            subcall(path)
    with pytest.raises(SystemExit, match="a subagent of this Manager made this call.*Nothing started"):
        proof(path, budget=120, clock=clock, sleep=sleep)
    assert clock.t == 5


def test_a_refusal_names_the_fallback_chain():
    for forklift in (False, True):
        text = str(oc_seat.fork_call_refusal("why", forklift=forklift))
        assert "why. Nothing started. Tell Dan in a line and fall back: a fresh quick worker" in text
        assert "with the context written into its socket" in text
        assert ("or launch the program yourself" in text) is forklift
        assert "two-step" not in text and "--fork-self --socket" not in text


# ------------------------------------------------------------------------------------ launch/admission/grammar

class Host:
    def __init__(self, record, *, health=None, ctx=None, rows=()):
        self.health = {"seat_fork": 1, "manager_fork": 1} if health is None else health
        self.record, self.rows, self.states, self.state_reads = record, list(rows), {}, []
        self.ctx = {"ok": True, "fraction_used": 0.30} if ctx is None else ctx
        self.socket_path = Path("/nonexistent/host.sock")

    def call(self, method, **params):
        if method == "state":
            eid = params["execution_id"]
            self.state_reads.append(eid)
            return self.record if eid == MGR else self.states.get(eid, next(
                (r for r in self.rows if r.get("execution_id") == eid), {}))
        if method == "list":
            return self.rows
        if method == "get_context_usage":
            return self.ctx
        raise AssertionError(method)


class NoStdin:
    def read(self, *a, **k):
        pytest.fail("the fork path read stdin")

    def fileno(self):
        pytest.fail("the fork path inspected stdin")

    def isatty(self):
        pytest.fail("the fork path inspected stdin")


@pytest.fixture
def forking(tmp_path, monkeypatch):
    record = {"execution_id": MGR, "role": "Manager", "cwd": str(tmp_path), "generation": 3,
              "requested_model": "claude-opus-5-5", "requested_effort": "max",
              "native_transcript_path_expected": write(tmp_path / "m.jsonl", one_call_manager())}
    state = {"host": Host(record), "started": []}
    monkeypatch.setattr(oc_claude, "connect", lambda path=None: state["host"])
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "219")
    monkeypatch.setattr(oc_seat.time, "time", lambda: NOW)
    monkeypatch.setattr(sys, "stdin", NoStdin())

    def forbidden(*a, **k):
        pytest.fail("a Manager fork constructed Workflowy or used a socket")
    monkeypatch.setattr(oc_seat, "Workflowy", forbidden)
    monkeypatch.setattr(oc_common, "Workflowy", forbidden)
    monkeypatch.setattr(oc_seat, "guard_socket", forbidden)
    monkeypatch.setattr(oc_seat, "SocketRunNumber", forbidden)
    state.update(receipt=None, receipts=[], dropped=[])          # receipt None: today's create-your-own fallback

    def fork_receipt(**kw):
        state["receipts"].append(kw)
        return state["receipt"]
    monkeypatch.setattr(oc_seat, "fork_receipt", fork_receipt)
    monkeypatch.setattr(oc_seat, "drop_fork_receipt", state["dropped"].append)
    state.update(packet_kinds=[], packet_saves=[])
    packet = SimpleNamespace(text=PACKET_TEXT, label=PACKET_LABEL, save=state["packet_saves"].append)

    def begin(kind):
        state["packet_kinds"].append(kind)
        return SimpleNamespace(result=lambda: packet)
    monkeypatch.setattr(oc_fork_packet, "begin", begin)

    def start(**kw):
        kw["precheck"](kw["host"])
        state["started"].append(kw)
        kw["on_id"](kw["execution_id"], {})
        return {"message_uuid": "abcdef0123", "acknowledged": True}
    monkeypatch.setattr(oc_claude, "start", start)
    state["env"] = {"CC_CONTEXT_EXECUTION_ID": MGR, "CC_CONTEXT_BINDING": "the-binding",
                    "CC_CONTEXT_HOST_SOCKET": "/nonexistent/host.sock"}
    for key, value in state["env"].items():
        monkeypatch.setenv(key, value)
    return state


def set_call(forking, *, title=TITLE, forklift=False, background=True):
    path = Path(forking["host"].record["native_transcript_path_expected"])
    write(path, one_call_manager((call_cmd(title, forklift=forklift), "toolu_1"), background=background))


def test_the_one_call_forks_a_titled_labelled_quick_fork_worker_and_a_forklift(forking, capsys):
    for forklift in (False, True):
        set_call(forking, title="X", forklift=forklift)
        fork = oc_seat.start_manager_fork(title="X", forklift=forklift, environ=forking["env"])
        kw = forking["started"][-1]
        assert fork == (kw["execution_id"], "toolu_1", True) and kw["socket"] is None
        assert kw["fork_from"] == MGR and kw["fork_self_binding"] == "the-binding"
        assert kw["role"] == "worker" and kw["cwd"] == forking["host"].record["cwd"] and kw["system_prompt"] is None
        assert (kw["model"], kw["effort"]) == ("claude-opus-5-5", "max")
        assert all(kw.get(k) is None for k in ("program", "parent", "agent"))
        labels = kw["labels"]
        kind = "🚜 forklift" if forklift else "⚡ quick fork worker"
        assert labels["title"] == f"Manager-Session-219 ▸ {kind} · X"
        assert {k: labels[k] for k in ("kind", "quick", "forked_from", "fork_source", "fork_point", "fork_entry",
                                       "manager_session", "composer", "variant", "fork_call", "fork_mode")} == {
            "kind": "fork", "quick": True, "forked_from": MGR, "fork_source": "manager", "fork_point": "call",
            "fork_entry": "call-entry-1", "manager_session": "219", "composer": "manager", "variant": "max",
            "fork_call": "toolu_1", "fork_mode": "background"}
        assert (labels.get("forklift") is True) is forklift and "job" not in labels and "socket" not in labels
        # The launch stamp: a forklift seeds and launches a program; a quick fork worker has no default row.
        stamp = {k: labels.get(k) for k in ("stamp_v", "row", "row_by", "leg", "launcher", "program")}
        assert stamp == ({"stamp_v": 1, "row": "FORKLIFT.seed_launch", "row_by": "default", "leg": 1,
                          "launcher": "oc_seat.forklift", "program": None} if forklift else
                         {"stamp_v": 1, "row": None, "row_by": None, "leg": 1, "launcher": "oc_seat.fork_self",
                          "program": None})
        assert kw["prompt"] == oc_seat.manager_fork_prompt(
            sid=fork.eid, manager=MGR, session="219", model="claude-opus-5-5", effort="max", cwd=kw["cwd"],
            title="X", tool_use_id="toolu_1", forklift=forklift, bell="auto" if forklift else "done"
        ) + "\n\n" + PACKET_TEXT
        assert oc_claude_usage.FORK_MESSAGE.match(kw["prompt"]).groups() == (fork.eid[3:], MGR[3:])
        assert kw["prompt"].endswith("===== END OF FIXED READS =====")
        assert labels["fork_packet"] == PACKET_LABEL
        assert validate_labels(labels)["fork_packet"] == PACKET_LABEL
        assert forking["packet_saves"][-1] == fork.eid
    assert forking["packet_kinds"] == ["fork", "forklift"]
    out = capsys.readouterr().out
    assert "· X" in out and "socket" not in out and "the-binding" not in out


def test_the_claude_packet_starts_before_call_proof_and_joins_before_launch(forking, monkeypatch):
    real_proof = oc_seat.manager_fork_call
    events = []
    packet = SimpleNamespace(text=PACKET_TEXT, label=PACKET_LABEL, save=lambda sid: events.append(("save", sid)))

    def result():
        events.append("join")
        assert forking["receipts"] and not forking["started"]
        return packet

    def begin(kind):
        events.append(("begin", kind))
        return SimpleNamespace(result=result)

    def proof(*args, **kwargs):
        events.append("proof")
        return real_proof(*args, **kwargs)

    monkeypatch.setattr(oc_fork_packet, "begin", begin)
    monkeypatch.setattr(oc_seat, "manager_fork_call", proof)
    fork = oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert events == [("begin", "fork"), "proof", "join", ("save", fork.eid)]


@pytest.mark.parametrize("failure", ["raise", "overrun"])
def test_a_gather_failure_or_overrun_appends_unavailable_and_still_forks(forking, monkeypatch, failure):
    def gather(kind, **_):
        if failure == "raise":
            raise RuntimeError("fixture gather failed")
        return oc_fork_packet.unavailable(kind, "late packet must not be used")

    monkeypatch.setattr(oc_fork_packet, "gather", gather)
    monkeypatch.setattr(oc_fork_packet, "begin", lambda kind: REAL_BEGIN(
        kind, deadline_s=5 if failure == "raise" else -2))
    monkeypatch.setattr(oc_fork_packet.Packet, "save", lambda self, sid: forking["packet_saves"].append(sid))
    fork = oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    why = "fixture gather failed" if failure == "raise" else "the gather overran its deadline"
    assert forking["started"][0]["prompt"].endswith("\n\n" + oc_fork_packet.unavailable("fork", why).text)
    assert forking["packet_saves"] == [fork.eid]


# ------------------------------------------------------------------------------------ the pre-created result AP

RCPT = "[ap:RCPT01]"
ROOT_ROWS = [{"uuid": "u-res", "name": "[ap:3J7T4A] 📌 RESIDUE — what accompanies the next conversation"},
             {"uuid": "u-218", "name": "Manager-Session-218 #wfy-ns--local #sift-sessions--expand"},
             {"uuid": "u-219", "name": "Manager-Session-219 #wfy-ns--local #sift-sessions--expand"}]


class FakeWorkflowy:
    """oc_common.Workflowy, faked: a log of calls and one reply (or exception, or coroutine) per family/verb."""

    def __init__(self, replies, log):
        self.replies, self.log = replies, log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params=None):
        self.log.append((family, verb, params))
        reply = self.replies[(family, verb)]
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = await reply()
        return json.dumps(reply)


@pytest.fixture
def wf(monkeypatch):
    """The real fork_receipt over a fake Workflowy and cache: Manager-Session-219 newest, 219-b its sub-Dock."""
    state = {"log": [], "kids": {oc_common.MANAGER_SESSIONS_DOCK: list(ROOT_ROWS),
                                 "u-219": [{"uuid": "u-219b", "name": "Manager-Session-219-b — a topic #curated--suppress"}]},
             "replies": {("anchor", "point.capture"): {"success": True, "detail": {"ap_id": RCPT, "uuid": "u-new"}},
                         ("node", "delete"): {"success": True}}}

    async def children(_wf, handle):
        state["log"].append(("children", handle))
        return "root", state["kids"].get(handle, [])
    monkeypatch.setattr(oc_seat, "cached_children", children)
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: FakeWorkflowy(state["replies"], state["log"]))
    monkeypatch.setattr(oc_seat, "Workflowy", lambda: pytest.fail("the receipt uses the light client"))
    monkeypatch.setattr(oc_seat, "_SESSION_OVERRIDE", None)
    return state


def captures(state):
    return [params for family, verb, params in (e for e in state["log"] if len(e) == 3) if verb == "point.capture"]


def test_a_session_dock_row_is_one_exact_uncompleted_name():
    rows = ROOT_ROWS + [{"uuid": "u-sub", "name": "Manager-Session-219-b #x"},
                        {"uuid": "u-2190", "name": "Manager-Session-2190 #wfy-ns--local"}]
    assert oc_seat.session_dock_row(rows, 219)["uuid"] == "u-219"            # not 2190, not the sub-Dock
    assert oc_seat.session_dock_row(rows, 219, "b")["uuid"] == "u-sub"
    assert oc_seat.session_dock_row(rows, 217) is None
    assert oc_seat.session_dock_row(rows + [{"uuid": "u-dup", "name": "Manager-Session-219"}], 219) is None
    assert oc_seat.session_dock_row([{"uuid": "u-c", "name": "Manager-Session-219", "completed": True}], 219) is None


@pytest.mark.parametrize("forklift", [False, True])
def test_the_receipt_is_captured_in_the_newest_session_dock_with_one_stub_line(wf, capsys, forklift):
    assert oc_seat.fork_receipt(title="X", sid=NEW, forklift=forklift, session="219") == RCPT
    kind, who = ("🚜 Forklift", "forklift") if forklift else ("🍴 Result", "quick fork worker")
    assert captures(wf) == [{"parent_handle": "u-219", "name": f"{kind} · X",
                             "content": f'Created by {who} "X" ({NEW}).', "ap_id": "auto"}]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("session,override,dock", [("219-b", "219-b", "u-219b"), ("218", "218", "u-218")])
def test_a_sub_session_or_deliberate_older_session_uses_its_own_dock(wf, monkeypatch, session, override, dock):
    monkeypatch.setattr(oc_seat, "_SESSION_OVERRIDE", override)
    assert oc_seat.fork_receipt(title="X", sid=NEW, forklift=True, session=session) == RCPT
    assert captures(wf)[0]["parent_handle"] == dock


@pytest.mark.parametrize("session", ["218", "?", "217", "219-c"])
def test_no_certain_dock_falls_back_with_one_line_and_no_write(wf, capsys, session):
    assert oc_seat.fork_receipt(title="X", sid=NEW, forklift=False, session=session) is None
    assert captures(wf) == []
    assert capsys.readouterr().out == (f"⚠️ 🍴 Result · X not pre-created (no certain Manager-Session-{session} Dock in "
                                       "the cache): the fork creates its own\n")


def test_a_workflowy_failure_or_slow_reply_falls_back_and_never_raises(wf, monkeypatch, capsys):
    wf["replies"][("anchor", "point.capture")] = RuntimeError("daemon unreachable")
    assert oc_seat.fork_receipt(title="X", sid=NEW, forklift=True, session="219") is None
    assert "🚜 Forklift · X not pre-created (daemon unreachable): the fork creates its own" in capsys.readouterr().out
    wf["replies"][("anchor", "point.capture")] = {"success": False, "error": {"code": "operation_failed"}}
    assert oc_seat.fork_receipt(title="X", sid=NEW, forklift=True, session="219") is None
    assert "the capture returned no AP-ID" in capsys.readouterr().out

    async def slow():
        await asyncio.sleep(1)
        return {"success": True, "detail": {"ap_id": RCPT}}
    wf["replies"][("anchor", "point.capture")] = slow
    monkeypatch.setattr(oc_seat, "FORK_RECEIPT_WAIT_S", 0.05)
    assert oc_seat.fork_receipt(title="X", sid=NEW, forklift=True, session="219") is None
    assert "no reply within 0s; if an empty one appears, it is this call's" in capsys.readouterr().out


def test_dropping_a_receipt_deletes_it_and_a_failed_delete_is_one_line(wf, capsys):
    oc_seat.drop_fork_receipt(RCPT)
    assert ("node", "delete", {"node_handle": RCPT}) in wf["log"] and capsys.readouterr().out == ""
    wf["replies"][("node", "delete")] = {"success": False, "error": {"code": "operation_failed"}}
    oc_seat.drop_fork_receipt(RCPT)
    assert f"⚠️ its pre-created receipt {RCPT} could not be deleted" in capsys.readouterr().out


@pytest.mark.parametrize("forklift", [False, True])
def test_the_call_pre_creates_the_result_ap_prints_it_first_and_names_it_in_the_first_message(
        forking, monkeypatch, capsys, forklift):
    forking["receipt"] = RCPT
    monkeypatch.setattr(oc_claude, "new_execution_id", lambda: NEW)
    set_call(forking, title="X", forklift=forklift)
    fork = oc_seat.start_manager_fork(title="X", forklift=forklift, environ=forking["env"])
    assert fork.eid == NEW and forking["receipts"] == [{"title": "X", "sid": NEW, "forklift": forklift, "session": "219"}]
    kw = forking["started"][-1]
    assert kw["prompt"] == oc_seat.manager_fork_prompt(
        sid=NEW, manager=MGR, session="219", model="claude-opus-5-5", effort="max", cwd=kw["cwd"], title="X",
        tool_use_id="toolu_1", forklift=forklift, bell="auto" if forklift else "done", receipt=RCPT
    ) + "\n\n" + PACKET_TEXT
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith(f"{'🚜 FORKLIFT' if forklift else '🍴 QUICK FORK WORKER'} {NEW} · fork of {MGR} ")
    assert first.endswith(f" · X · {'receipt' if forklift else 'result'} {RCPT}")
    assert forking["dropped"] == []
    assert kw["labels"]["result"] == RCPT   # where oc_ask files the fork's own 💬 Q&As


@pytest.mark.parametrize("code", [1, 5, 6, 7, 8])
def test_a_launch_refused_before_the_fork_exists_deletes_its_receipt_and_an_unknown_one_keeps_it(
        forking, monkeypatch, capsys, code):
    forking["receipt"] = RCPT

    def fail(**kw):
        raise oc_backend.SeatError("fixture start error", code)
    monkeypatch.setattr(oc_claude, "start", fail)
    with pytest.raises(oc_backend.SeatError):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    unknown = code == oc_backend.EXIT_UNKNOWN
    assert forking["dropped"] == ([] if unknown else [RCPT])
    assert ("is kept: still only its stub line means the fork never started" in capsys.readouterr().out) is unknown


def test_an_in_lock_refusal_deletes_the_receipt_and_an_earlier_refusal_makes_none(forking):
    forking["receipt"] = RCPT
    busy = {"execution_id": "cc-x", "forked_from": MGR, "state": "ready", "owner": "host",
            "native_session_state": "running", "labels": {"title": "a fork"}}
    forking["host"].rows = [busy] * oc_seat.MAX_LIVE_MANAGER_FORKS
    with pytest.raises(SystemExit, match="12 forks of this Manager are still live"):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert len(forking["receipts"]) == 1 and forking["dropped"] == [RCPT]
    forking["host"].ctx = {"ok": True, "fraction_used": 0.71}
    with pytest.raises(SystemExit, match="past the 65% fork limit"):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert len(forking["receipts"]) == 1                     # the room check runs before any write


@pytest.mark.parametrize("forklift", [False, True])
def test_a_pre_created_receipt_changes_only_where_the_fork_writes(forklift):
    """With the call's AP, the fork fills it in below its stub rather than replacing it; the first-lines order stays."""
    kw = dict(sid=NEW, manager=MGR, session="219", model="claude-opus-5-5", effort="max", cwd="/mnt/e/x/manager-sessions",
              title="X", tool_use_id="toolu_1", forklift=forklift, bell="done")
    made = "the local Anchor Point this call already made in this session's Dock; do not create another"
    text = oc_seat.manager_fork_prompt(**kw)
    birth = (("write your receipt: one local Anchor Point in this session's Dock, `🚜 Forklift · X` (`ap_id: auto`), "
              f'creating its stub first: `Created by forklift "X" ({NEW}).`. ',
              f"write your receipt into {RCPT} (`🚜 Forklift · X`), {made}. ") if forklift else
             ("write your result, and any PARTIAL, to a local Anchor Point in this session's Dock (`🍴 Result · X`, "
              f'`ap_id: auto`), creating its stub first: `Created by quick fork worker "X" ({NEW}).`; ',
              f"write your result, and any PARTIAL, into {RCPT} (`🍴 Result · X`), {made}; "))
    changes = (birth, ('--receipt "[ap:RECEIPT]"', f'--receipt "{RCPT}"'))
    for old, new in changes:
        assert text.count(old) == 1
        text = text.replace(old, new, 1)
    assert oc_seat.manager_fork_prompt(**kw, receipt=RCPT) == text
    native = oc_seat.manager_fork_prompt(**kw, receipt=RCPT, runtime="opencode")
    assert f'In one `shell` call, write both UTF-8 files in project scratch and run `oc.sh seat report --receipt "{RCPT}"' in native
    assert "`node.append_note`" not in native


@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("failure", [None, "capture", "append"])
def test_report_cli_writes_the_child_then_appends_under_the_stub(
        forklift, failure, tmp_path, monkeypatch, capsys):
    human_file = tmp_path / "human.md"
    human_file.write_text("The change is ready.\n", encoding="utf-8")
    report_file = tmp_path / "report.md"
    report = (f"ROUTE: PROCEED\nNo overlap.\nWorker: {NEW}\n\n"
              "For the human →\n\n**Done.**\n" + ("RING: AT END · routine\n" if forklift else ""))
    report_file.write_text(report, encoding="utf-8")
    child = "[ap:HUMAN1]"
    stub = oc_seat.fork_receipt_stub("Use both", NEW, forklift)
    note = stub
    operations = []

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def call(self, family, verb, params):
            nonlocal note
            operations.append((family, verb))
            if verb == "point.capture":
                assert params == {"parent_handle": RCPT, "name": "🗣️ For the human · Use both",
                                  "tags": ["prog-human"], "ap_id": "auto",
                                  "content": f"The change is ready.\n\nFull record → {RCPT}"}
                return '{"success": false}' if failure == "capture" else json.dumps(
                    {"success": True, "detail": {"ap_id": child}})
            assert failure != "capture" and params["node_handle"] == RCPT
            assert params["text"] == report.rstrip("\n").replace("For the human →", f"For the human → {child}")
            if failure == "append":
                return '{"success": false, "error": {"message": "append failed"}}'
            note += params["separator"] + params["text"]
            return '{"success": true}'

    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", Workflowy)
    monkeypatch.setattr(sys, "argv", ["oc_seat", "report", "--receipt", RCPT, "--title", "Use both",
                                     "--human-file", str(human_file), "--report-file", str(report_file)])
    assert oc_seat.main() == (1 if failure else 0)
    assert operations == [("anchor", "point.capture")] + (
        [] if failure == "capture" else [("node", "append_note")])
    captured = capsys.readouterr()
    if failure:
        assert not captured.out and note == stub
        assert "Report not confirmed" in captured.err
        if failure == "append":
            assert f"Human child {child} is already saved" in captured.err
    else:
        assert not captured.err
        assert captured.out == RCPT + "\n" + note.removeprefix(stub + "\n\n") + "\n"
        assert captured.out.splitlines()[:2] == [RCPT, "ROUTE: PROCEED"]
        assert captured.out.splitlines()[-1] == ("RING: AT END · routine" if forklift else "**Done.**")


def test_a_subagent_caller_is_refused(forking):
    forking["host"].record["role"] = "worker"
    with pytest.raises(SystemExit, match="works only from a Claude Manager.*fork never forks.*Nothing started"):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert forking["started"] == [] and forking["packet_kinds"] == [] and forking["packet_saves"] == []


@pytest.mark.parametrize("forklift", [False, True])
def test_fork_self_variant_sets_only_the_forks_launch_effort(forking, monkeypatch, forklift):
    set_call(forking, forklift=forklift)
    before = dict(forking["host"].record)
    monkeypatch.setattr(sys, "argv", quick_argv(*(["--forklift"] if forklift else []),
                                              "--variant", "high", "--doorbell", "none"))
    assert oc_seat.main() == 0
    kw = forking["started"][-1]
    assert (kw["model"], kw["effort"]) == ("claude-opus-5-5", "high")
    assert kw["labels"]["variant"] == "high" and " at high" in kw["prompt"]
    assert kw["fork_from"] == MGR and kw["system_prompt"] is None
    assert forking["host"].record == before  # same native fork path; no setting change on the Manager


@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("extra, effort", [((), "max"), (("--variant", "xhigh"), "xhigh"), (("#high",), "high")])
def test_fork_self_model_runs_the_fork_on_another_claude_model_with_one_cold_cache_line(
        forking, monkeypatch, capsys, forklift, extra, effort):
    set_call(forking, forklift=forklift)
    forking["host"].ctx = {"ok": True, "fraction_used": 0.30, "occupancy_tokens": 301_234}
    before = dict(forking["host"].record)
    model = "anthropic/claude-fable-5-2" + (extra[0] if extra[:1] == ("#high",) else "")
    flags = extra if extra[:1] == ("--variant",) else ()
    monkeypatch.setattr(sys, "argv", quick_argv(*(["--forklift"] if forklift else []), "--model", model, *flags,
                                              "--doorbell", "none"))
    assert oc_seat.main() == 0
    kw = forking["started"][-1]
    assert (kw["model"], kw["effort"]) == ("claude-fable-5-2", effort)    # level the Manager's (max) unless given
    assert kw["labels"]["model_ref"] == f"anthropic/claude-fable-5-2#{effort}" and kw["labels"]["variant"] == effort
    assert f"claude-fable-5-2 at {effort}" in kw["prompt"]
    assert kw["fork_from"] == MGR and kw["fork_self_binding"] == "the-binding" and kw["system_prompt"] is None
    assert forking["host"].record == before                              # the same native fork; the Manager untouched
    out = capsys.readouterr().out
    cold = [line for line in out.splitlines() if "cold cache" in line]
    assert cold == ["⚠️  --model claude-fable-5-2 (the Manager runs claude-opus-5-5): a cold cache, since the prompt "
                    "cache is per model, so the fork's first call writes the Manager's whole conversation again "
                    "(~301K tokens)"]
    assert f"anthropic/claude-fable-5-2#{effort} · Claude Code on Max" in out   # the announce line names the model


def test_fork_self_model_on_the_managers_own_model_is_no_cold_fork(forking, monkeypatch, capsys):
    set_call(forking)
    monkeypatch.setattr(sys, "argv", quick_argv("--model", "anthropic/claude-opus-5-5", "--doorbell", "none"))
    assert oc_seat.main() == 0
    assert (forking["started"][-1]["model"], forking["started"][-1]["effort"]) == ("claude-opus-5-5", "max")
    assert "cold cache" not in capsys.readouterr().out


@pytest.mark.parametrize("model, match, early", [
    ("openai/gpt-6", r"takes only anthropic/\* models.*Nothing started", True),
    ("opencode-go/deepseek-v4.1-flash", r"takes only anthropic/\* models.*Nothing started", True),
    ("claude-fable-5-2", r"model must be provider/model.*Nothing started", True),
    ("anthropic/gpt-6", r"the Claude host admits.*\n   Nothing started", False),
    ("anthropic/claude-fable-5-2#high --variant xhigh", r"conflicts with --variant.*\n   Nothing started", False),
])
def test_fork_self_model_refusals_start_nothing_and_make_no_receipt(forking, monkeypatch, model, match, early):
    set_call(forking)
    spec, _, variant = model.partition(" --variant ")
    if early:                                                    # refused before the host is even reached
        monkeypatch.setattr(oc_claude, "connect", lambda path=None: pytest.fail("a refused --model reached the host"))
    with pytest.raises((SystemExit, oc_backend.SeatError), match=match):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"], model=spec, variant=variant or None)
    assert forking["started"] == [] and forking["receipts"] == [] and forking["dropped"] == []


@pytest.mark.parametrize("code", [1, 5, 6, 7, 8])
def test_a_pre_announcement_unknown_start_names_its_id_without_claiming_nothing_started(
        forking, monkeypatch, capsys, code):
    seen = []

    def fail(**kw):
        seen.append(kw["execution_id"])
        raise oc_backend.SeatError("fixture start error", code)
    monkeypatch.setattr(oc_claude, "new_execution_id", lambda: NEW)
    monkeypatch.setattr(oc_claude, "start", fail)
    monkeypatch.setattr(sys, "argv", quick_argv())
    assert oc_seat.main() == code
    assert seen == [NEW] and forking["started"] == []
    captured = capsys.readouterr()
    output = captured.out + captured.err
    if code == oc_backend.EXIT_UNKNOWN:
        assert f"⚠️ the launch outcome is unknown: check oc.sh seat info {NEW} before calling again." in captured.out
        assert "Nothing started" not in output
    else:
        assert "   Nothing started.\n" in captured.out
        assert "the launch outcome is unknown" not in output


def test_a_failed_first_input_names_the_fork_and_releases_only_its_live_slot(forking, tmp_path, monkeypatch, capsys):
    from test_oc_claude import ForkStartClock, ForkStartHost
    host = ForkStartHost(tmp_path, races=2)
    host.records = {MGR: forking["host"].record}
    host.context = {"ok": True, "fraction_used": 0.30}
    forking["host"] = host
    timer = ForkStartClock()

    def start(**kw):
        return REAL_START(**kw, ready_budget=4, poll=0.25, clock=timer, sleep=timer.sleep)
    monkeypatch.setattr(oc_claude, "start", start)
    monkeypatch.setattr(oc_claude, "new_execution_id", lambda: NEW)
    monkeypatch.setattr(sys, "argv", quick_argv())
    assert oc_seat.main() == 1
    captured = capsys.readouterr()
    assert f"🍴 QUICK FORK WORKER {NEW}" in captured.out
    assert "the Manager is working" not in captured.err and "the fork is working on its own turn" in captured.err
    assert NEW in captured.err and "nothing was delivered; its live-fork slot was released" in captured.err
    assert "Nothing started" not in captured.out + captured.err
    assert host.sent == [] and host.methods().count("send") == 2 and host.methods().count("launch") == 1
    assert oc_seat.live_manager_forks(host, MGR) == []
    assert oc_seat.claimed_fork_calls(host) == {"toolu_1"}  # release is not permission to repeat this launch


def test_what_a_manager_fork_refuses(forking, capsys):
    def refused(match, env=None, error=SystemExit):
        with pytest.raises(error, match=match) as e:
            oc_seat.start_manager_fork(title=TITLE, environ=forking["env"] if env is None else env)
        assert "Nothing started" in str(e.value) and forking["started"] == []
    refused("runs only inside a Claude Code Manager", env={})
    host = forking["host"]
    host.health = {"seat_fork": 1}
    refused("predates Manager forks", error=oc_backend.SeatError)
    host.health = {"seat_fork": 1, "manager_fork": 1}
    host.ctx = {"ok": True, "fraction_used": 0.71}
    refused(r"at 71% of its window, past the 65% fork limit.*fresh quick worker.*in an emergency, run the "
            r"same call again with `--allow-high-context`")
    host.ctx = {"ok": True, "fraction_used": 0.20}
    busy = {"execution_id": "cc-x", "forked_from": MGR, "state": "ready", "owner": "host",
            "native_session_state": "running", "labels": {"title": "a fork"}}
    host.rows = [busy] * oc_seat.MAX_LIVE_MANAGER_FORKS
    assert oc_seat.MAX_LIVE_MANAGER_FORKS == 12
    refused("12 forks of this Manager are still live")
    host.rows = [{**busy, "native_session_state": "idle", "primary_turn_open": False,
                  "last_input_uuid": "m1", "first_launched_at": NOW - 10}] * 3
    host.ctx = {"ok": False, "reason": "no completed model call yet"}
    oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert "context reading is unknown" in capsys.readouterr().out


def test_the_limit_is_65_percent_and_its_refusal_names_the_emergency_flag(forking):
    assert oc_seat.MANAGER_FORK_ROOM == 0.65
    forking["host"].ctx = {"ok": True, "fraction_used": 0.65}                  # at the limit is still inside
    oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert len(forking["started"]) == 1
    forking["host"].ctx = {"ok": True, "fraction_used": 0.66}
    with pytest.raises(SystemExit) as e:
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert str(e.value) == (
        "❌ the Manager is at 66% of its window, past the 65% fork limit: a fork starts where the Manager stands and "
        "would have little room to work. Use a fresh quick worker instead (`oc.sh seat quick --agent "
        "quick-opus55-xhigh --socket \"[ap:JOB]\" --no-wait`), with the context it needs written into its socket, or, "
        "in an emergency, run the same call again with `--allow-high-context`. Nothing started.")
    assert len(forking["started"]) == 1


@pytest.mark.parametrize("forklift", [False, True])
def test_allow_high_context_forks_past_the_limit_with_one_line(forking, monkeypatch, capsys, forklift):
    forking["host"].ctx = {"ok": True, "fraction_used": 0.71}
    set_call(forking, forklift=forklift)
    monkeypatch.setattr(sys, "argv", quick_argv(*(["--forklift"] if forklift else []), "--allow-high-context",
                                              "--doorbell", "none"))
    assert oc_seat.main() == 0
    assert len(forking["started"]) == 1 and forking["receipts"]                # the receipt is made as usual
    out = capsys.readouterr().out
    assert "started:" in out.splitlines()[0] and "no doorbell was requested" in out.splitlines()[0]
    assert "⚠️ forking at 71% of the Manager's window, past the 65% limit (--allow-high-context)" in out.splitlines()
    assert out.count("--allow-high-context") == 1


def test_allow_high_context_inside_the_limit_says_nothing_and_belongs_to_fork_self(forking, monkeypatch, capsys):
    oc_seat.start_manager_fork(title=TITLE, environ=forking["env"], allow_high_context=True)
    assert len(forking["started"]) == 1 and "--allow-high-context" not in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "quick", "--agent", "quick-ds41-flash", "--socket", "[ap:JOB001]",
                                      "--allow-high-context"])
    with pytest.raises(SystemExit, match=r"--allow-high-context belong to the one-call `--fork-self`"):
        oc_seat.main()


@pytest.mark.parametrize("live", [8, 11])
def test_a_burst_can_start_the_ninth_through_twelfth_manager_fork(forking, live):
    busy = {"execution_id": "cc-x", "forked_from": MGR, "state": "ready", "owner": "host",
            "native_session_state": "running", "labels": {"title": "another fork"}}
    forking["host"].rows = [busy] * live
    oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert len(forking["started"]) == 1


def test_the_subagent_guard_starts_no_fork_even_beside_a_refused_main_chain_call(forking):
    path = Path(forking["host"].record["native_transcript_path_expected"])
    calls = one_call_manager()
    calls[-1]["timestamp"] = iso(1)
    write(path, calls + [entry("user", [answer("toolu_1", "Nothing started")])])
    subcall(path)
    with pytest.raises(SystemExit, match="a subagent of this Manager made this call.*Nothing started"):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert forking["started"] == []


def test_a_call_that_already_made_a_fork_is_refused_inside_the_lock(forking, monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "claimed_fork_calls", lambda host: set())
    forking["host"].rows = [{"execution_id": "cc-other", "forked_from": MGR, "state": "ready", "owner": "host",
                             "native_session_state": "idle", "last_input_uuid": "m1", "first_launched_at": NOW - 10,
                             "labels": {"fork_call": "toolu_1"}}]
    with pytest.raises(SystemExit, match="this call already made a fork: cc-other.*Nothing started"):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert forking["started"] == [] and "was created but no fork started" not in capsys.readouterr().out


def test_the_precheck_counts_twelve_live_forks_inside_the_start_lock_before_the_quota_guard(forking, monkeypatch):
    order = []

    @contextmanager
    def lock(host, budget=120.0):
        order.append("lock")
        try:
            yield
        finally:
            order.append("unlock")

    class Admitted(Exception):
        pass

    def quota(*a, **k):
        order.append("quota")
        raise Admitted()
    monkeypatch.setattr(oc_seat, "claimed_fork_calls", lambda host: set())  # isolate the precheck's list, not proof's
    monkeypatch.setattr(oc_claude, "start", REAL_START)
    monkeypatch.setattr(oc_claude, "start_lock", lock)
    monkeypatch.setattr(oc_claude, "quota_guard", quota)
    host = forking["host"]
    plain = host.call
    host.call = lambda method, **p: (order.append(method) if method == "list" else None, plain(method, **p))[1]
    busy = {"execution_id": "cc-x", "forked_from": MGR, "state": "ready", "owner": "host",
            "native_session_state": "running", "labels": {"title": "a fork"}}
    host.rows = [busy] * 11
    with pytest.raises(Admitted):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert order == ["lock", "list", "quota", "unlock"]
    order.clear()
    host.rows = [busy] * 12
    with pytest.raises(SystemExit, match="12 forks of this Manager are still live \\(at most 12\\)"):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert order == ["lock", "list", "unlock"]


def test_a_fork_between_launch_and_first_message_keeps_its_place(forking):
    host = forking["host"]
    busy = {"execution_id": "cc-busy", "forked_from": MGR, "state": "ready", "owner": "host",
            "native_session_state": "running", "labels": {}}
    unsent = {**busy, "execution_id": "cc-unsent", "native_session_state": "idle", "last_input_uuid": None,
              "first_launched_at": NOW - 10}
    host.rows = [busy] * 11 + [unsent]
    with pytest.raises(SystemExit, match="12 forks of this Manager are still live.*"):
        oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert forking["started"] == []
    unsent["first_launched_at"] = NOW - oc_claude.UNSENT_GRACE - 100
    oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert len(forking["started"]) == 1


def test_missing_summary_fields_read_state_for_this_managers_forks_only(forking):
    host = forking["host"]
    own = {"execution_id": "cc-own", "forked_from": MGR, "state": "ready", "owner": "host",
           "native_session_state": "idle", "labels": {}}
    other = {**own, "execution_id": "cc-other", "forked_from": "cc-another-manager"}
    host.states["cc-own"] = {**own, "last_input_uuid": None, "first_launched_at": NOW - 10}
    host.rows, host.state_reads = [own, other], []
    assert [r["execution_id"] for r in oc_seat.live_manager_forks(host, MGR)] == ["cc-own"]
    assert host.state_reads == ["cc-own"]


NO_SOCKET_FORM = ('❌ --fork-self has no socket form: the fork is this conversation, and its job is what was just asked. '
                  'Run oc.sh seat quick --fork-self [--forklift] --title "‹what›" in the background '
                  '(Bash run_in_background: true, timeout: 3600000): the call is its doorbell. '
                  'A Manager meeting this refusal has an old system prompt, started before the merge; '
                  'a fresh Manager Session has the new one. Nothing started.')


def quick_argv(*extra, title=TITLE, row="IMPL.primary"):
    return ["oc_seat.py", "quick", "--fork-self", *([] if title is None else ["--title", title]),
            *([] if row is None else ["--row", row]), *extra]


@pytest.mark.parametrize('login', ['parent', 'default', 'third'])
def test_claude_self_fork_login_flag_reaches_only_that_fork(forking, monkeypatch, login):
    monkeypatch.setattr(sys, 'argv', quick_argv('--login', login, '--doorbell', 'none'))
    assert oc_seat.main() == 0
    assert forking['started'][-1]['login'] == login


def test_login_flag_is_refused_on_fresh_quick_and_opencode_forks(forking, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['oc_seat.py', 'quick', '--agent', 'quick-opus55-high',
                                     '--socket', '[ap:JOB]', '--login', 'parent'])
    with pytest.raises(SystemExit, match='--login.*belong to.*--fork-self'):
        oc_seat.main()
    with pytest.raises(SystemExit, match='--login applies only to a Claude'):
        oc_seat.start_manager_fork(title=TITLE, login='default',
                                   environ={'OPENCODE_SESSION_ID': 'ses_manager'})
    assert forking['started'] == []


def test_fork_self_takes_no_id_and_no_seat_flags(monkeypatch):
    for extra in (["--agent", "quick-opus55-high"], ["--fork-from", MGR], ["--before", "msg_x"],
                  ["--map", "[ap:MAP001]"], ["--no-map"], ["--program", "[ap:PROG01]"],
                  ["--parent-seat", "ses_helper"], ["--parent", "[ap:DOCK01]"], ["--helper"], ["--target", "0.4"],
                  ["--no-wait"], ["--timeout", "9"], ["--force"]):
        monkeypatch.setattr(sys, "argv", quick_argv(*extra))
        with pytest.raises(SystemExit, match="--fork-self takes only.*Nothing started"):
            oc_seat.main()


def test_the_one_call_grammar_refuses_socket_first_blank_title_and_wrong_bell_without_reading_stdin(monkeypatch):
    monkeypatch.setattr(sys, "stdin", NoStdin())
    monkeypatch.setattr(oc_seat, "start_manager_fork", lambda **k: pytest.fail("a refused call reached the fork"))
    monkeypatch.setattr(sys, "argv", quick_argv("--socket", "[ap:OLD001]", "--agent", "quick-opus55-high"))
    with pytest.raises(SystemExit) as e:
        oc_seat.main()
    assert str(e.value) == NO_SOCKET_FORM
    for title in (None, "", "   "):
        monkeypatch.setattr(sys, "argv", quick_argv(title=title))
        with pytest.raises(SystemExit, match="needs --title.*Nothing started"):
            oc_seat.main()
    for bell in ("launch", "program"):
        monkeypatch.setattr(sys, "argv", quick_argv("--doorbell", bell))
        with pytest.raises(SystemExit, match="a quick fork worker's call rings when it finishes; --doorbell none.*Nothing started"):
            oc_seat.main()
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "quick", "--agent", "quick-opus55-high"])
    with pytest.raises(SystemExit) as e:
        oc_seat.main()
    assert e.value.code == 2  # other routes still require --socket, as argparse did


def test_the_boom_groups_a_manager_fork_under_its_manager():
    manager = {"execution_id": MGR, "role": "Manager", "labels": None}
    fork = {"execution_id": NEW, "role": "worker", "forked_from": MGR, "socket": None,
            "labels": {"title": "Manager-Session-219 ▸ ⚡ quick fork worker · x", "kind": "fork",
                       "quick": True, "manager_session": "219", "forked_from": MGR}}
    sessions = [oc_claude_view.session_of(manager), oc_claude_view.session_of(fork)]
    assert sessions[1]["metadata"]["forked_from"] == MGR
    owner = oc_running.RunningOwners(sessions).owner(NEW)
    assert (owner.kind, owner.identity, owner.evidence) == ("manager", MGR, "fork source")
    assert not oc_running.is_manager_session(sessions[1])


# ------------------------------------------------------------------------------------ the call is its bell

@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("background", [False, True])
def test_doorbell_none_starts_and_returns_without_a_bell_or_wait(forking, monkeypatch, capsys, forklift, background):
    set_call(forking, forklift=forklift, background=background)

    def never(*a, **k):
        pytest.fail("--doorbell none armed or waited")
    monkeypatch.setattr(oc_doorbell, "identify_caller", never)
    monkeypatch.setattr(oc_doorbell, "arm", never)
    monkeypatch.setattr(oc_seat, "wait_any", never)
    monkeypatch.setattr(oc_seat, "forklift_wait", never)
    monkeypatch.setattr(sys, "argv", quick_argv(*(["--forklift"] if forklift else []), "--doorbell", "none"))
    assert oc_seat.main() == 0
    kw = forking["started"][-1]
    eid = kw["execution_id"]
    kind = "🚜 FORKLIFT" if forklift else "🍴 QUICK FORK WORKER"
    out = capsys.readouterr().out
    assert f"{kind} {eid} · {TITLE} started · no doorbell (--doorbell none): read its final message: " \
           f"oc.sh seat info {eid} --tail 20000" in out
    assert "foreground" not in out and BELLS["none"] in kw["prompt"] and kw["socket"] is None


@pytest.mark.parametrize("extra", [(), ("--forklift",), ("--forklift", "--doorbell", "program")])
def test_a_foreground_one_call_forks_and_returns_with_the_doorbell_line(forking, monkeypatch, capsys, extra):
    forklift = "--forklift" in extra
    set_call(forking, forklift=forklift, background=None)

    def never(*a, **k):
        pytest.fail("a foreground call armed or waited")
    monkeypatch.setattr(oc_seat, "wait_any", never)
    monkeypatch.setattr(oc_doorbell, "identify_caller", never)
    monkeypatch.setattr(sys, "argv", quick_argv(*extra))
    assert oc_seat.main() == 0
    kw = forking["started"][-1]
    out = capsys.readouterr().out
    assert "🛎️ No doorbell: nothing will wake you when" in out and "this call ran in the foreground" in out
    assert ("--tail 20000" in out) is not forklift
    assert ("--forklift" in out) is forklift
    assert ("--doorbell program" in out) is ("program" in extra)
    assert kw["labels"]["fork_mode"] == "foreground" and BELLS["foreground"] in kw["prompt"]


class Bell:
    def __init__(self, log, target):
        self.log, self.target, self.lines, self.refused = log, target, [], False

    def handed_over(self):
        return None

    def disarm(self):
        self.log.append(("disarm", self.target))


@pytest.mark.parametrize("code", [2, 5])
def test_the_background_call_is_its_quick_fork_workers_doorbell(forking, monkeypatch, capsys, code):
    caller = oc_doorbell.Caller(MGR, "claude", 1.0, "Manager-Session-219")
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (caller, None))
    log, waits = [], []
    monkeypatch.setattr(oc_doorbell, "arm", lambda target, who, **k: (log.append(("arm", target)), Bell(log, target))[1])

    def wait(sid, max_s, superseded=None, tail=None, result_text=None):
        waits.append((sid, max_s, superseded, tail))
        return code
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    monkeypatch.setattr(sys, "argv", quick_argv("--max", "60"))
    assert oc_seat.main() == (0 if code == 2 else code)
    eid = forking["started"][-1]["execution_id"]
    assert log == [("arm", eid), ("disarm", eid)]
    assert waits[0][:2] == (eid, 60) and waits[0][2] is not None and waits[0][3] == oc_seat.FORK_RESULT_TAIL == 20000
    assert f"oc_seat.sh wait {eid} --max 60 --tail 20000` before you end your turn" in capsys.readouterr().out


@pytest.mark.parametrize("doorbell", [None, "program"])
def test_the_background_forklift_passes_the_caller_and_bell_to_its_waiter(forking, monkeypatch, doorbell):
    set_call(forking, forklift=True)
    caller = oc_doorbell.Caller(MGR, "claude", 1.0, "Manager-Session-219")
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (caller, None))
    seen = []
    monkeypatch.setattr(oc_seat, "forklift_wait", lambda fork, **k: (seen.append((fork, k)), 2)[1])
    monkeypatch.setattr(sys, "argv", quick_argv("--forklift", *([] if doorbell is None else ["--doorbell", doorbell])))
    assert oc_seat.main() == 0
    assert seen == [(forking["started"][-1]["execution_id"], {"doorbell": doorbell, "max_s": 3000, "caller": caller})]
    prompt = forking["started"][-1]["prompt"]
    assert BELLS[doorbell or "auto"] in prompt
    assert ("`RING: NOW · ‹why, a few words›`" in prompt) is (doorbell is None)   # the default is auto
