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
import oc_common
import oc_doorbell
import oc_fork_packet
import oc_running
import oc_seat
import oc_telemetry
from claude_headless.host import validate_labels
from engine.store import Store

REAL_START = oc_claude.start
REAL_BEGIN = oc_fork_packet.begin
REAL_GATHER = oc_fork_packet.gather
REAL_SAVE_WHEN_READY = oc_fork_packet.save_when_ready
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
    "auto": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and prints your final message, with every launch line if you launched programs; for the one quick program you launch, your RING line (the launch doctrine) may make it ring once instead, when that program stops.",
    "launch": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and prints your final message, with every launch line if you launched programs.",
    "program": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and prints your final message; if you launched exactly one quick program, it waits for that program's stop and rings once then, printing your final message with the program's.",
    "none": "It has returned, ringing nothing: the Manager reads your final message when it looks.",
    "foreground": "It has returned; the Manager rings its own doorbell on you.",
}

# The auto bell's RING paragraph, now in the launch group's Launch doctrine, for one quick program among any launches.
PINNED_RING_LINE = (
    "\n\n**Your RING line, when you launched exactly one quick program: does your report wake the Manager now?** "
    "A ring wakes the Manager, which then reads its "
    "whole conversation again, so ring at your own end only when your report is worth that now. Write `RING: NOW` "
    "when it holds something Dan should hear before the program finishes: a question or a decision only he can "
    "give; your answer to something he asked (his \"I could have sworn …\" answered \"the option never existed\"); "
    "a finding that changes what he does next or that he can use at once (the delete he asked for already exists "
    "behind press-and-hold); a restart, cost or action he will owe; a surprise (a narrower scope, another route, a "
    "launch that nearly did not happen). Write `RING: AT END` for a routine launch, whose report records what "
    "was asked and how you seeded it and can wait for the program's result: the call then rings once, when the "
    "program stops, with your final message above the program's. When unsure, ring now. It is the last line of "
    "your report, and so of your final message, alone and in exactly this form: `RING: NOW · ‹why, a few "
    "words›` or `RING: AT END · ‹why, a few words›`. With nothing launched, a full program, or two or more "
    "programs, the call rings when you finish whatever it says; a missing or malformed line rings now.")

# Independently pinned: the reader-keyed head (unchanged since P7), Dan's low-context choice ([ap:WMYD5B] §2) and
# ED8NGJ Part B with ruling 1 ([ap:QPRLEC], contract [ap:NO3P6I] §2.4).
PINNED_HEAD = (
    "You are a FORK (session {sid}) of {manager}, the Claude Manager conversation of Manager-Session-{session}, copied "
    "just after the call that started you. You are a fork of the Manager, doing one job for it. Everything above is that "
    "conversation, what Dan said and what the Manager read and did, and you hold it as your own. One difference survives "
    "the copy: Dan's own messages are his words, and what the Manager wrote about what he said, decided or wants is the "
    "Manager's reading. Before you write a decision, rule or requirement into a job, Brief, spec, gate or result as Dan's, "
    "find it in his own messages above and quote it; otherwise attribute it to the Manager, or to the report it came "
    "from. An item in a ✋ *Interpretations and decisions* list, wherever you see one, is the Manager's reading or "
    "choice, never Dan's unless his own words above confirm it: carry any your job rests on as the Manager's, and "
    "expect a correction by steer. The call that created you is the `oc.sh seat quick {call} … --title {title}` call above (tool call "
    "{tool_use_id}): it took effect, and you are its result. {bell} Never run it, or any `--fork-self`, again. Your copy "
    "may show that call as stopped, interrupted or answered with \"No response requested.\": that is your copy, not the "
    "Manager's. The same goes for every other background task the Manager started (its timers, doorbells, other fork "
    "calls): a notice in your copy may mark them stopped, because they run in the Manager's process, not yours. They are "
    "the Manager's to track: don't report them as stopped, and never re-arm them.")
PINNED_ROOM = (
    "**First, your room.** You start as full as the Manager you were copied from: call `context_status` before anything "
    "else. If you are too full to do this job properly, the choice is yours: (a) a quick, narrow version of the job, "
    "saying what you left out; (b) a thorough prompt, in a local Anchor Point in this session's Dock, for a fresh "
    "top-level quick worker that takes your role (`oc.sh seat quick --agent ‹a quick-… agent› --socket \"[ap:…]\" --row "
    "‹CODE› --no-wait`: not a fork, not your helper), handed on, your report naming its id and its `oc.sh seat wait "
    "‹id›` line; or (c), only when you are approaching 70%, back to the Manager at once, saying there is not enough "
    "room, so it can curate and do the job next session. For (b) and (c) your `Programs:` block is `- none · ‹why›` "
    "unless you touched a program.")
PINNED_TURN_INTO = (
    "**What this fork may turn into.** Your job is Dan's request, on its topic. Programs are how such work is carried, "
    "and which ones is yours to decide. You may answer it yourself; find the programs the topic belongs to and ask them, "
    "tell them, follow up with them or resume them; or start one or more quick programs, after your launch reads (a full "
    "program only when his words ask for one). Programs his request names come first: a program he named takes the "
    "request as its follow-up, exactly as ⚡ QUICK PROGRAM's *Follow-ups* says. A program you chose is offered it, and "
    "may decline. With a live Conductor, run `oc.sh ask \"[ap:PROG]\" --max 540 --when-idle 300` with the text `Offer "
    "from fork {sid} (Manager-Session-{session}): Dan did not name your program; I chose it for his request below. Reply "
    "TAKE and I record it as your follow-up, or DECLINE: ‹your reason›.`, then Dan's words verbatim. On TAKE, write its "
    "`↪ Follow-up` child with the line `Chosen by fork {sid}; taken by Conductor -NNN (Q&A [ap:…])`, then the steer. On "
    "DECLINE, or no answer within the wait, the request stays yours: a new quick program, another program that fits, or "
    "back to the Manager with what you tried and the reason. With no live Conductor there is no offer. A sealed program "
    "reopens only on Dan's words while its root is live; once archived, a new quick program names it as reading. "
    "PROGRAM ENGAGEMENT [ap:FWSV8B], in your routing reads, gives the guidelines for all of this, and they are "
    "guidelines. Whatever you do, the `Programs:` lines of your report name every program you engaged, resumed, created or were "
    "declined by, or say `none`. Beyond that request you steer, wait on, seal, resume, cancel or restart nothing.")

PINNED_HELPER_POOLS = (
    "(DeepSeek on Dan's OpenCode Go), `quick-ds41ollama-flash` (Ollama Cloud Max), "
    "`quick-ds41cmdcode-flash` (Command Code GOAT), `quick-ds41opendesign-flash` (Open Design Go Max), "
    "coldest open posture band first, with ladder order breaking ties. A closed or wall pool is skipped while "
    "another has room. `quick-ds41-flash` on OpenRouter and CAST's remaining steps [ap:DDXU5A] stay outage and "
    "refusal fallbacks, including a later provider error, on the same socket. "
    "An agent name alone does not pin a pool: fixed-pool starts, including live proofs and tests, pass "
    "`--model`; a program can close the other DeepSeek families through its allocator line. "
    "This applies to quick helpers and seat helpers in every program, quick job, fork, forklift and Manager-direct job; "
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

PACKET_TEXT = "===== FIXED READS · fake =====\nFake live reads\n===== END OF FIXED READS ====="
PACKET_LABEL = "fake · 81 B · ok 1 · cut — · missing —"
FIRST_PACKET = SimpleNamespace(text=PACKET_TEXT, parts={"always": PACKET_TEXT}, label=PACKET_LABEL)
PINNED_REPORT_CALL = (
    "**Your report.** Write structured JSON for `oc.sh seat report --report-json`, never a prose routing "
    "template. Its required fields are "
    f"`fork_session: {NEW}`, `manager_session_id: {MGR}`, "
    "`manager_session_num: 219`, `manager_session_sub: \"\"`, "
    "`fork_kind: quick_fork`, and `route_kind` from "
    "`steered|waiting|ask_dan|launched|boom|done`. Use `launched` when you launched a program, `boom` for "
    "a boom-only answer, otherwise the actual disposition. Put the clause's route comparison and the outcome "
    "(done, partial or failed), evidence, files, commits and anything the Manager must decide or do into "
    "`route_summary` (or a literal narrative file passed as `--report-file` when no summary is set). "
    "For each program you engaged, resumed, created or were declined by, add a `programs` item with "
    "`program_ap`, `disposition` (`engaged|resumed|created|declined|none`) and `note`: its phrase, the "
    "Purpose paragraph you gave each launch, its job and shape Brief, worker and Conductor ids, launch line, "
    "Q&A or steer links, and any declined reason and what you did instead. With no program, record one "
    "`{disposition: none, program_ap: null, note: why no program was needed}` item. Record a pending "
    "steered handover in `pending_program_ap` and `pending_reason`, not a parenthesized prose hint. "
    "For one quick program, commit `ring_mode: now|at_end` and `ring_reason` according to the launch "
    "doctrine's choice; its displayed RING line is only a one-way mirror of those fields. A final-message "
    "line never sets the doorbell: without a committed row it returns needs attention with no ring. "
    "The separate human file is short and stands alone: what you did or found, each program you created "
    "by its phrase, and anything Dan must decide. "
    "In one Bash call, write the title, human and JSON UTF-8 files in project scratch and run "
    '`oc.sh seat report --receipt "[ap:RECEIPT]" --title-file ‹title file› '
    '--human-file ‹human file› --report-json ‹JSON file›`. The command commits SQLite FIRST, captures the one '
    "`🗣️ For the human` child titled for this fork (`prog-human`, `ap_id: auto`, no `Created by` line), "
    "commits its AP-ID, adds its `Full record →` backlink, and appends the rendered receipt below the stub. "
    "It prints a two-line receipt naming the human child's AP-ID, not the report body. End with the "
    "receipt's AP-ID first, then your account with `For the human → [ap:…]` filled in, under 20,000 "
    "characters. The doorbell prints that message; the Manager quotes and links the child to Dan. "
    "A fork boom appends each boom's own final output to the receipt byte for byte "
    "(`node.append_note` with `text_file`) and writes no human child: it finishes with the same structured "
    "command and `--no-human` in place of the human file, so its rendered report lands below that output."
)


def note(*, forklift=False, bell="auto"):
    return oc_seat.manager_fork_prompt(sid=NEW, manager=MGR, session="219", model="claude-opus-5-5", effort="max",
                                       cwd="/mnt/e/x/manager-sessions", title="X", tool_use_id="toolu_1",
                                       forklift=forklift, bell=bell)


@pytest.mark.parametrize("forklift", [False, True])
def test_the_opening_note_begins_with_the_fork_sentence_and_readers_use_typed_metadata(forklift):
    text = note(forklift=forklift)
    assert text.startswith(f"You are a FORK (session {NEW}) of {MGR}, ")
    assert not hasattr(oc_claude_usage, "FORK_MESSAGE")
    assert oc_claude_usage.fork_base({"forked_from": MGR}) == MGR[3:]
    steps = [{"k": "user", "t": 50_000, "text": "Dan: fork yourself"}, {"k": "assistant", "t": 60_000, "text": "copied"},
             {"k": "user", "t": 100_000, "text": "Reworded fork opening"}, {"k": "assistant", "t": 110_000, "text": "own work"}]
    assert oc_telemetry.own_steps({"sid": NEW, "kind": "fork", "forked_from": MGR, "created": 100_000}, steps) == steps[2:]
    assert oc_telemetry.own_steps({"sid": MGR, "created": 50_000}, steps) == steps


@pytest.mark.parametrize("forklift", [False, True])
def test_the_opening_note_says_what_the_fork_is_and_is_not(forklift):
    text = note(forklift=forklift)
    for words in ("You are a fork of the Manager, doing one job for it.", "Manager-Session-219", "(tool call toolu_1)",
                  "Never run it, or any `--fork-self`, again.", "There is no socket and no job note",
                  "write your result, and any PARTIAL, to a local Anchor Point", f"({oc_seat.QUICK_RULES},",
                  "you do not talk to Dan", f"Never pass {MGR} to any script.", "Leave the Agent and SendMessage tools unused",
                  f"--parent-seat {NEW} --no-wait", "/mnt/e/x/manager-sessions is not your project",
                  "Anchor Points are encouraged, consolidated there; your helpers' sockets", "ap_id: auto",
                  f"tagged `{oc_seat.RESULT_TAG}`", "the receipt's AP-ID first", "the Manager quotes and links the child to Dan",
                  "`--no-human`", "oc.sh seat fork-reads"):
        assert words in text, words
    for gone in ("launch no program", "only a forklift does", "PROCEED means doing your assigned job",
                 "You are no longer the Manager", "You are now the Manager's FORKLIFT", "exactly one program",
                 "Before each launch, do the allocator's seed step"):
        assert gone not in text, gone
    hint = "The call carries `--forklift`: the Manager read Dan's words as asking for a program"
    assert (hint in text) is forklift
    assert ("`oc.sh seat fork-reads --group all`" in text) is forklift
    assert (fork_receipt_name := ("🚜 Forklift · X" if forklift else "🍴 Result · X")) in text, fork_receipt_name
    assert f'Created by {"forklift" if forklift else "quick fork worker"} "X" ({NEW}).' in text


@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("bell", list(BELLS))
def test_every_opening_note_pins_its_head_room_and_turn_and_keeps_the_readers_order(forklift, bell):
    """The head (every reader keys on it), Dan's low-context choice right after it, then the job, then what the fork
    may turn into, its reads, routing and report, in that order; one text for both kinds, the hint changing only the
    call line, its result's name, its Worker word and its first batch."""
    text = note(forklift=forklift, bell=bell)
    head = PINNED_HEAD.format(sid=NEW, manager=MGR, session="219", title="X", tool_use_id="toolu_1", bell=BELLS[bell],
                              call="--fork-self --forklift" if forklift else "--fork-self")
    assert text.startswith(head + "\n\n" + PINNED_ROOM + "\n\nYour job is what was asked for just before that call")
    assert "\n\n" + PINNED_TURN_INTO.format(sid=NEW, session="219") + "\n\n**Your reads.**" in text
    marks = ("**First, your room.**", "Your job is what was asked", "**What this fork may turn into.**",
             "**Your reads.**", "route by 🚦 PARALLEL PROGRAMS", "**Your report.**")
    at = [text.index(m) for m in marks]
    assert at == sorted(at)
    assert PINNED_HELPER_POOLS in text and PINNED_ROUTING_TAIL.rstrip() in text
    assert text.count(oc_seat.PLAN_THEN_READ) == 1
    for forbidden in ("{socket}", "[ap:JOB]", "Your job is the note of", "## Result", "## PARTIAL", "RING: AT END"):
        assert forbidden not in text
    source = inspect.getsource(oc_seat.manager_fork_prompt)
    for forbidden in ('Your job is the note of', 'mode="socket"'):
        assert forbidden not in source  # DoD 9 scoped by [ap:6VFMYB]


@pytest.mark.parametrize("forklift", [False, True])
def test_the_report_is_structured_json_with_pinned_identity_routing_and_programs(forklift):
    """Contract [ap:MBG56M] §2.2: the fork commits typed identity, routing, ring choice and program dispositions;
    the final message is display only and never parser input."""
    text = note(forklift=forklift)
    assert "the receipt's AP-ID first, then your account with `For the human → [ap:…]` filled in" in text
    report = text[text.index("**Your report.**"):text.index("In one Bash call, write the title")]
    marks = ("Write structured JSON for `oc.sh seat report --report-json`, never a prose routing template",
             f"`fork_session: {NEW}`", f"`manager_session_id: {MGR}`", "`manager_session_num: 219`",
             "`manager_session_sub: \"\"`", f"`fork_kind: {'forklift' if forklift else 'quick_fork'}`",
             "`route_kind` from `steered|waiting|ask_dan|launched|boom|done`",
             "`route_summary` (or a literal narrative file passed as `--report-file` when no summary is set)",
             "add a `programs` item with `program_ap`, `disposition` (`engaged|resumed|created|declined|none`) and `note`",
             "With no program, record one `{disposition: none, program_ap: null, note: why no program was needed}` item",
             "Record a pending steered handover in `pending_program_ap` and `pending_reason`",
             "commit `ring_mode: now|at_end` and `ring_reason`",
             "its displayed RING line is only a one-way mirror of those fields",
             "A final-message line never sets the doorbell",
             "The separate human file is short and stands alone")
    at = [report.index(m) for m in marks]
    assert at == sorted(at)
    assert "ROUTE line and one-sentence comparison" not in report
    assert "Worker:" not in report and "your `Programs:` block" not in report
    expected = PINNED_REPORT_CALL.replace(
        "`fork_kind: quick_fork`", f"`fork_kind: {'forklift' if forklift else 'quick_fork'}`")
    assert expected in text


@pytest.mark.parametrize("forklift", [False, True])
def test_overlap_routing_reads_its_routing_group_and_keeps_the_recorded_request_exception(forklift):
    text = note(forklift=forklift)
    assert PINNED_ROUTING_TAIL.rstrip() in text
    for words in ("[ap:8TRTVQ]", "oc.sh view --running --records", "oc.sh view --recent 30 --records",
                  "with its two program views from your routing group", "never reuse copies from the conversation",
                  "blind to other sessions", "run `oc.sh view --running --records` once more in your last read batch",
                  "The clause's git overview, for each repository the work will change, is yours to run",
                  "Read the routing group before you route, and the launch group before you launch anything",
                  "Its exit 2 names what was not saved", "Put the clause's route comparison and the outcome"):
        assert words in text, words


@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("bell", ["auto", "launch", "program"])
def test_the_launch_doctrine_lives_in_the_launch_group_for_each_program_launched(forklift, bell):
    doctrine = oc_seat.launch_doctrine(sid=NEW, session="219", title="X", forklift=forklift, bell=bell)
    first = note(forklift=forklift, bell=bell)
    for words in ("**Launch doctrine: for each program you launch.**", "You launch for the Manager, one program at a time",
                   "a full one only when Dan's words ask for one", "you write its job and run `oc.sh quick --full`",
                   "You write no StageConfiguration, SkyView or seed of your own and read no seeding page",
                  "Before each launch, do the allocator's seed step", "*Allocator seed advice* block",
                  "status page [ap:153CP4]", "a full launch with no note only warns",
                  "A real blocker means do not launch that program",
                  "Minor issues and soft signals are not a launch gate", "it is 219 by the shared stamp",
                  "slightly discouraged but encouraged when of clear value",
                  "Edit no other existing Anchor Point", "Launch each program once, in the foreground",
                  "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/jobs/quick-‹slug›.md",
                   "--title-file T --authority-file A --purpose-file P [--queue-note-file Q]",
                   "`oc.sh quick --full …` with `[--brief-file B]`, no `--route` and no worker flags",
                   "## Dan's words on the shape (verbatim)", "## Readings (the fork's, not Dan's)",
                   "The shape never goes into the job: workers read the job, only the Conductor reads the Brief",
                   "No shape words: no Brief", "add no support piece he did not name",
                  "repeat it in your report immediately after its `Worker:` line, one per program you launched",
                   "Skip QUICK PROGRAM's background launch and its doorbell step", "writes each program's card and no Board row",
                   "the Manager adds a full program's Board row from your report", "Write nothing to the Board",
                   "**Stay available to a full program's Conductor:**", "Q1 · the fork's reading:",
                   "Q1 · not settled: Dan's", "Never answer for what was said after your copy ends",
                  "never run it again", "its `- created` line",
                  "`## Readings` block (readings that are the Manager's or the fork's, not Dan's)",
                  "so none of them reaches the program as his"):
        assert words in doctrine, words
        assert words not in first, words
    assert f'Each opens with `{oc_seat.fork_receipt_stub("X", NEW, forklift)}` so curation picks it up' in doctrine
    assert doctrine.endswith(PINNED_RING_LINE) is (bell == "auto")
    assert ("RING:" in doctrine) is (bell == "auto")
    native = oc_seat.launch_doctrine(sid=NEW, session="219", title="X", forklift=forklift, bell=bell, runtime="opencode")
    assert "in one `shell` call" in native and "the `shell` tool, `timeout: 300000`" in native
    assert "Write nothing to the Board" in native and "Use the tools you actually have" not in native
    assert "oc.sh launch … --seeded" not in doctrine and "its one Board-row insert" not in doctrine


def test_the_first_message_is_the_text_then_the_always_group_then_the_held_back_menu(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_fork_packet, "PACKET_DIR", tmp_path)
    first = oc_seat.fork_first_message("TEXT", FIRST_PACKET, NEW)
    assert first.startswith("TEXT\n\n" + PACKET_TEXT + "\n\n===== HELD-BACK READS · gathered as you start, saved by "
                            "group · `oc.sh seat fork-reads` lists them =====\n| # | Read | Group | Size | File |")
    assert first.endswith("\n===== END OF HELD-BACK READS =====")
    assert f"| 14 | Launch doctrine | launch | ≤ 24 KB | `{tmp_path}/{NEW}.launch.md` |" in first
    assert f"`{tmp_path}/{NEW}.routing.md`" in first and "Quick worker rules |" not in first


def test_the_opencode_text_names_its_own_tools():
    native = oc_seat.manager_fork_prompt(sid=NEW, manager=MGR, session="219", model="m", effort="e", cwd="/c",
                                         title="X", tool_use_id="t", forklift=False, bell="auto", runtime="opencode")
    assert "the OpenCode Manager conversation" in native and "role worker, OpenCode" in native
    assert "Leave the `subagent` tool unused" in native and "In one `shell` call" in native
    assert "(`read`, by offset windows when one read returns only part)" in native and "allow_large" not in native
    assert native.endswith("never a native subagent for program work.")


@pytest.mark.parametrize("equals", [False, True])
@pytest.mark.parametrize("title", [TITLE, "recon: is 'scout' ambiguous (no edits)"])
def test_a_background_one_call_is_proved_by_its_title(tmp_path, equals, title):
    path = write(tmp_path / "m.jsonl", one_call_manager((call_cmd(title, equals=equals) + " | tail -n 5", "toolu_1")))
    assert proof(path, title) == ("call-entry-1", "toolu_1", True)
    path = write(tmp_path / "f.jsonl", one_call_manager(background=None))
    assert proof(path) == ("call-entry-1", "toolu_1", False)


def test_a_title_file_call_never_proves_the_inline_self_fork_title(tmp_path):
    """The door matches the literal title in the shell call. A file form would need the proof redesigned; it is
    deliberately not offered on --fork-self, and this pins that it cannot sneak through as a match."""
    path = write(tmp_path / "m.jsonl", one_call_manager(
        ("bash x/oc.sh seat quick --fork-self --title-file - <<'EOF'\n" + TITLE + "\nEOF", "toolu_1")))
    with pytest.raises(SystemExit, match=r"no Bash call holding `--fork-self` and exactly this title.*Nothing started"):
        proof(path)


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
    state.update(packet_kinds=[], packet_saves=[], packet_texts=[], packet=FIRST_PACKET)
    pending = SimpleNamespace(until=0.0, result=lambda texts=None: pytest.fail("the starter waited for the gather"))

    def begin(groups=oc_fork_packet.GROUPS, **kw):
        state["packet_kinds"].append(groups)
        return pending

    def gather(groups=oc_fork_packet.GROUPS, **kw):
        assert groups == "always"
        return FIRST_PACKET

    def save_when_ready(got, fork_id, texts=None):
        assert got is pending
        state["packet_saves"].append(fork_id)
        state["packet_texts"].append(texts)
        return SimpleNamespace(is_alive=lambda: False, join=lambda timeout=None: None)
    monkeypatch.setattr(oc_fork_packet, "begin", begin)
    monkeypatch.setattr(oc_fork_packet, "gather", gather)
    monkeypatch.setattr(oc_fork_packet, "save_when_ready", save_when_ready)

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
        assert fork[:3] == (kw["execution_id"], "toolu_1", True) and kw["socket"] is None
        assert kw["fork_from"] == MGR and kw["fork_self_binding"] == "the-binding"
        assert kw["role"] == "worker" and kw["cwd"] == forking["host"].record["cwd"] and kw["system_prompt"] is None
        assert (kw["model"], kw["effort"]) == ("claude-opus-5-5", "max")
        assert all(kw.get(k) is None for k in ("program", "parent", "agent"))
        labels = kw["labels"]
        kind = "🚜 forklift" if forklift else "⚡ quick fork worker"
        assert labels["title"] == f"Manager-Session-219 ▸ {kind} · X"
        assert {k: labels[k] for k in ("kind", "quick", "forked_from", "fork_source", "fork_point", "fork_entry",
                                       "manager_session", "composer", "variant", "fork_call", "fork_mode")} == {
            "kind": "manager_fork", "quick": True, "forked_from": MGR, "fork_source": "manager", "fork_point": "call",
            "fork_entry": "call-entry-1", "manager_session": "219", "composer": "manager", "variant": "max",
            "fork_call": "toolu_1", "fork_mode": "background"}
        assert (labels.get("forklift") is True) is forklift and "job" not in labels and "socket" not in labels
        # The launch stamp: a forklift seeds and launches a program; a quick fork worker has no default row.
        stamp = {k: labels.get(k) for k in ("stamp_v", "row", "row_by", "leg", "launcher", "program")}
        assert stamp == ({"stamp_v": 1, "row": "FORKLIFT.seed_launch", "row_by": "default", "leg": 1,
                          "launcher": "oc_seat.forklift", "program": None} if forklift else
                         {"stamp_v": 1, "row": None, "row_by": None, "leg": 1, "launcher": "oc_seat.fork_self",
                          "program": None})
        assert kw["prompt"] == oc_seat.fork_first_message(oc_seat.manager_fork_prompt(
            sid=fork.eid, manager=MGR, session="219", model="claude-opus-5-5", effort="max", cwd=kw["cwd"],
            title="X", tool_use_id="toolu_1", forklift=forklift, bell="auto"), FIRST_PACKET, fork.eid)
        assert kw["prompt"].startswith(f"You are a FORK (session {fork.eid}) of {MGR}, ")
        assert oc_claude_usage.fork_base({"labels": labels}) == MGR[3:]
        assert kw["prompt"].endswith("===== END OF HELD-BACK READS =====")
        assert labels["fork_packet"] == PACKET_LABEL
        assert validate_labels(labels)["fork_packet"] == PACKET_LABEL
        assert forking["packet_saves"][-1] == fork.eid
        assert forking["packet_texts"][-1] == {oc_fork_packet.LAUNCH_DOCTRINE: oc_seat.launch_doctrine(
            sid=fork.eid, session="219", title="X", forklift=forklift, bell="auto")}
    assert forking["packet_kinds"] == [oc_fork_packet.GROUPS] * 2
    out = capsys.readouterr().out
    assert "· X" in out and "socket" not in out and "the-binding" not in out


def test_the_claude_gather_starts_before_call_proof_and_the_first_message_never_waits_for_it(forking, monkeypatch):
    real_proof, real_start = oc_seat.manager_fork_call, oc_claude.start
    events = []

    def begin(groups=oc_fork_packet.GROUPS, **kw):
        events.append(("begin", groups))
        return SimpleNamespace(until=0.0, result=lambda texts=None: pytest.fail("the starter waited for the gather"))

    def proof(*args, **kwargs):
        events.append("proof")
        return real_proof(*args, **kwargs)

    def start(**kw):
        events.append("first message")
        return real_start(**kw)

    def save_when_ready(pending, fork_id, texts=None):
        events.append(("save when ready", fork_id))
        return None
    monkeypatch.setattr(oc_fork_packet, "begin", begin)
    monkeypatch.setattr(oc_fork_packet, "save_when_ready", save_when_ready)
    monkeypatch.setattr(oc_seat, "manager_fork_call", proof)
    monkeypatch.setattr(oc_claude, "start", start)
    fork = oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    assert events == [("begin", oc_fork_packet.GROUPS), "proof", "first message", ("save when ready", fork.eid)]


@pytest.mark.parametrize("failure", ["raise", "overrun"])
def test_a_gather_failure_or_overrun_never_holds_the_first_message_and_saves_unavailable_groups(
        forking, monkeypatch, tmp_path, failure):
    monkeypatch.setattr(oc_fork_packet, "PACKET_DIR", tmp_path / "packets")
    monkeypatch.setattr(oc_fork_packet, "gather", REAL_GATHER)
    monkeypatch.setattr(oc_fork_packet, "save_when_ready", REAL_SAVE_WHEN_READY)
    monkeypatch.setattr(oc_fork_packet, "begin", lambda groups=oc_fork_packet.GROUPS: REAL_BEGIN(
        groups, deadline_s=5 if failure == "raise" else -2))

    def outcomes(groups, deadline_s):
        raise RuntimeError("fixture gather failed")
    monkeypatch.setattr(oc_fork_packet, "_outcomes", outcomes)
    fork = oc_seat.start_manager_fork(title=TITLE, environ=forking["env"])
    always = oc_fork_packet.unavailable("always", "fixture gather failed").parts["always"]
    assert "\n\n" + always + "\n\n===== HELD-BACK READS" in forking["started"][0]["prompt"]
    fork.saver.join(10)
    why = "fixture gather failed" if failure == "raise" else "the gather overran its deadline"
    launch = (tmp_path / "packets" / f"{fork.eid}.launch.md").read_text(encoding="utf-8")
    assert f"✗ missing: {why}: run `oc.sh posture`" not in launch      # posture's row names both sources
    assert f"✗ missing: {why}" in launch and "**Launch doctrine: for each program you launch.**" in launch
    assert json.loads((tmp_path / "packets" / f"{fork.eid}.json").read_text(encoding="utf-8"))["fork"] == fork.eid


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
    kind_tag = oc_seat.FORKLIFT_TAG if forklift else oc_seat.FORK_RESULT_TAG
    assert captures(wf) == [{"parent_handle": "u-219", "name": f"{kind} · X",
                             "content": f'Created by {who} "X" ({NEW}).', "ap_id": "auto",
                             "tags": ["sift-programs--expand", kind_tag], "record_kind": "socket"}]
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
    assert kw["prompt"] == oc_seat.fork_first_message(oc_seat.manager_fork_prompt(
        sid=NEW, manager=MGR, session="219", model="claude-opus-5-5", effort="max", cwd=kw["cwd"], title="X",
        tool_use_id="toolu_1", forklift=forklift, bell="auto", receipt=RCPT), FIRST_PACKET, NEW)
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith(f"{'🚜 FORKLIFT' if forklift else '🍴 QUICK FORK WORKER'} {NEW} · ")
    assert f"fork of {MGR}" not in first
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
              title="X", tool_use_id="toolu_1", forklift=forklift, bell="auto")
    made = "the local Anchor Point this call already made in this session's Dock; do not create another"
    text = oc_seat.manager_fork_prompt(**kw)
    name, who = ("🚜 Forklift · X", "forklift") if forklift else ("🍴 Result · X", "quick fork worker")
    birth = (f"write your result, and any PARTIAL, to a local Anchor Point in this session's Dock (`{name}`, "
             f'`ap_id: auto`, tagged `sift-programs--expand`), creating its stub first: `Created by {who} "X" ({NEW}).`; ',
             f"write your result, and any PARTIAL, into {RCPT} (`{name}`), {made}; ")
    changes = (birth, ('--receipt "[ap:RECEIPT]"', f'--receipt "{RCPT}"'))
    for old, new in changes:
        assert text.count(old) == 1
        text = text.replace(old, new, 1)
    assert oc_seat.manager_fork_prompt(**kw, receipt=RCPT) == text
    native = oc_seat.manager_fork_prompt(**kw, receipt=RCPT, runtime="opencode")
    assert (f'In one `shell` call, write the title, human and JSON UTF-8 files in project scratch and run '
            f'`oc.sh seat report --receipt "{RCPT}"') in native
    assert "`node.append_note`" not in native


@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("failure", [None, "capture", "append"])
def test_report_commits_sqlite_then_captures_the_child_then_appends_the_rendered_receipt(
        forklift, failure, tmp_path, monkeypatch, capsys):
    """Commit before any Workflowy call; commit the child under CAS before the append; a failed mirror keeps the row."""
    human_file = tmp_path / "human.md"
    human_file.write_text("The change is ready.\n", encoding="utf-8")
    report_json = tmp_path / "report.json"
    report_json.write_text(json.dumps({
        "fork_session": NEW, "manager_session_num": 219, "manager_session_id": MGR,
        "fork_kind": "forklift" if forklift else "quick_fork", "route_kind": "done",
        "route_summary": "No overlap.", "receipt_ap": RCPT,
        "ring_mode": "at_end" if forklift else None, "ring_reason": "routine" if forklift else None,
        "programs": [{"disposition": "none", "program_ap": None, "note": "the fork did it itself"}],
    }), encoding="utf-8")
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork: ([], None))
    child = "[ap:HUMAN1]"
    operations, seen, appended = [], [], []

    def row():
        with Store.reader() as store:
            found = store.read("SELECT version, human_page_ap, route_kind FROM seats_fork_reports "
                               "WHERE fork_session=?", (NEW,))
        assert len(found) == 1
        return dict(found[0])

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def call(self, family, verb, params):
            operations.append((family, verb))
            if verb == "point.capture":
                committed = row()
                assert committed["human_page_ap"] is None and committed["version"] == 1
                seen.append(("capture", committed["version"]))
                assert params == {"parent_handle": RCPT, "name": "🗣️ For the human · Use both",
                                  "tags": ["prog-human"], "ap_id": "auto", "record_kind": "human",
                                  "content": f"The change is ready.\n\nFull record → {RCPT}"}
                return '{"success": false}' if failure == "capture" else json.dumps(
                    {"success": True, "detail": {"ap_id": child}})
            assert (family, verb) == ("node", "append_note") and params["node_handle"] == RCPT
            committed = row()
            assert committed["human_page_ap"] == child and committed["version"] == 2
            seen.append(("append", committed["version"]))
            appended.append(params["text"])
            if failure == "append":
                return '{"success": false, "error": {"message": "append failed"}}'
            return '{"success": true}'

    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", Workflowy)
    monkeypatch.setattr(sys, "argv", ["oc_seat", "report", "--receipt", RCPT, "--title", "Use both",
                                     "--human-file", str(human_file), "--report-json", str(report_json)])
    assert oc_seat.main() == (1 if failure else 0)
    assert operations == [("anchor", "point.capture")] + (
        [] if failure == "capture" else [("node", "append_note")])
    captured = capsys.readouterr()
    if failure:
        assert not captured.out
        assert len(appended) == (0 if failure == "capture" else 1)
        assert "Report committed, but Workflowy mirror not confirmed" in captured.err
        committed = row()
        assert committed["route_kind"] == "done"
        if failure == "append":
            assert committed["human_page_ap"] == child and committed["version"] == 2
            assert f"Human child {child} is already saved" in captured.err
        else:
            assert committed["human_page_ap"] is None and committed["version"] == 1
        return
    assert not captured.err and seen == [("capture", 1), ("append", 2)]
    body = appended[0]
    assert body.splitlines()[0] == RCPT and body.splitlines()[1] == "ROUTE: DONE · No overlap."
    assert f"For the human → {child}" in body
    assert "Programs:\n- none · the fork did it itself" in body
    assert ("RING: AT END · routine" in body) is forklift
    assert captured.out.splitlines() == [
        f"✅ report appended → {RCPT} · human → {child} · {len(body.encode('utf-8'))} B",
        f"Final message: {RCPT} on line 1, then your account with For the human → {child}.",
    ]
    assert "ROUTE: DONE" not in captured.out and "the fork did it itself" not in captured.out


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
    assert f"anthropic/claude-fable-5-2#{effort} · {TITLE}" in out   # the announce line names the model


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
                  "Run oc.sh seat quick --fork-self [--forklift] --title 'short words' in the background "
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
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "quick", "--agent", "quick-opus55-high"])
    with pytest.raises(SystemExit) as e:
        oc_seat.main()
    assert e.value.code == 2  # other routes still require --socket, as argparse did


def test_the_boom_groups_a_manager_fork_under_its_manager():
    manager = {"execution_id": MGR, "role": "Manager", "labels": None}
    fork = {"execution_id": NEW, "role": "worker", "forked_from": MGR, "socket": None,
            "labels": {"title": "Manager-Session-219 ▸ ⚡ quick fork worker · x", "kind": "fork",
                       "quick": True, "manager_session": "219", "forked_from": MGR}}
    from engine.meta.rules import session_of  # Meta's Claude adapter (spec VXED27 §5 M1)
    sessions = [session_of(manager), session_of(fork)]
    assert sessions[1]["metadata"]["forked_from"] == MGR
    from engine.meta.rules import RunningOwners  # Meta's ownership ladder (spec VXED27 §5 M1)
    owner = RunningOwners(sessions).owner(NEW)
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
    monkeypatch.setattr(oc_seat, "fork_wait", never)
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
    assert "🛎️ No doorbell (" in out and "this call ran in the foreground" in out
    assert f"wait --fork {kw['execution_id']}" in out and "--forklift" not in out.replace("--fork-self --forklift", "")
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
def test_the_background_call_is_every_forks_doorbell(forking, monkeypatch, capsys, code):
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
    assert f"oc_seat.sh wait --fork {eid} --max 60` in bg" in capsys.readouterr().out


@pytest.mark.parametrize("forklift", [False, True])
@pytest.mark.parametrize("doorbell", [None, "launch", "program"])
def test_the_background_call_passes_the_caller_and_bell_to_its_waiter(forking, monkeypatch, doorbell, forklift):
    set_call(forking, forklift=forklift)
    caller = oc_doorbell.Caller(MGR, "claude", 1.0, "Manager-Session-219")
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (caller, None))
    seen = []
    monkeypatch.setattr(oc_seat, "fork_wait", lambda fork, **k: (seen.append((fork, k)), 2)[1])
    monkeypatch.setattr(sys, "argv", quick_argv(*(["--forklift"] if forklift else []),
                                                *([] if doorbell is None else ["--doorbell", doorbell])))
    assert oc_seat.main() == 0
    assert seen == [(forking["started"][-1]["execution_id"], {"doorbell": doorbell, "max_s": 3000, "caller": caller})]
    prompt = forking["started"][-1]["prompt"]
    assert BELLS[doorbell or "auto"] in prompt
    assert "RING: NOW" not in prompt                                   # the RING paragraph is the launch group's
    assert forking["packet_texts"][-1][oc_fork_packet.LAUNCH_DOCTRINE].endswith(PINNED_RING_LINE) is (doorbell is None)


# ------------------------------------------------------------------------------------ one call: report, reads, grammar

class ReportWorkflowy:
    """seat report's light client, faked: capture, append, read and edit, each logged."""

    def __init__(self, log, name="[ap:RCPT01] 🍴 Result · Use both #sift-programs--expand"):
        self.log, self.name = log, name

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def call(self, family, verb, params):
        self.log.append((verb, params))
        if verb == "point.capture":
            return json.dumps({"success": True, "detail": {"ap_id": "[ap:HUMAN1]"}})
        return json.dumps({"success": True})

    async def read_note(self, handle):
        self.log.append(("read", handle))
        return self.name, "stub"


def report_args(tmp_path, report="", *, human="Done.", no_human=False, **fields):
    """Structured `seat report` args; `report` is the optional narrative, stored as route_summary."""
    payload = {
        "fork_session": NEW, "manager_session_num": 219, "manager_session_id": MGR,
        "fork_kind": "quick_fork", "route_kind": "done", "receipt_ap": RCPT,
        "programs": [{"disposition": "none", "program_ap": None, "note": "No program was needed."}],
    }
    if report:
        payload["route_summary"] = report
    payload.update(fields)
    (tmp_path / "report.json").write_text(json.dumps(payload), encoding="utf-8")
    human_file = None
    if human is not None:
        human_file = tmp_path / "human.md"
        human_file.write_text(human, encoding="utf-8")
    return SimpleNamespace(receipt=RCPT, title="Use both", human_file=None if no_human else human_file,
                           report_file=None, report_json=str(tmp_path / "report.json"),
                           program_json=None, program_item=None, no_human=no_human)


@pytest.mark.parametrize("fields,message", [
    ({"manager_session_num": None}, "manager_session_num must be an int >= 1"),
    ({"manager_session_num": 0}, "manager_session_num must be an int >= 1, not 0"),
    ({"manager_session_id": None}, "manager_session_id is not a runtime session id"),
    ({"fork_kind": None}, "fork_kind must be one of quick_fork, forklift"),
    ({"route_kind": "proceed"}, "route_kind must be one of steered, waiting, ask_dan, launched, boom, done"),
    ({"receipt_ap": None}, "Give --receipt or receipt_ap inside --report-json"),
    ({"programs": "none"}, "programs must be a JSON array of structured program rows"),
])
def test_report_refuses_invalid_input_before_any_persistent_write(tmp_path, monkeypatch, capsys, fields, message):
    log = []
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: ReportWorkflowy(log))
    args = report_args(tmp_path, **fields)
    if "receipt_ap" in fields:
        args.receipt = None                   # clear the CLI override so the JSON's null is the missing receipt
    with pytest.raises(SystemExit, match=message + r".*Nothing was written") as excinfo:
        oc_seat.cmd_report(args)
    assert log == [] and not (tmp_path / "engine" / "engine.sqlite3").exists()
    assert "Nothing was written" in str(excinfo.value)


def test_report_refuses_missing_required_fields_before_any_persistent_write(tmp_path, monkeypatch):
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: pytest.fail("no Workflowy write for an invalid report"))
    args = SimpleNamespace(receipt=RCPT, title="Use both", human_file=None, no_human=True,
                           report_file=None, report_json=str(empty), program_json=None, program_item=None)
    with pytest.raises(SystemExit, match=r"missing a required argument: 'manager_session_num'.*Nothing was written"):
        oc_seat.cmd_report(args)
    assert not (tmp_path / "engine" / "engine.sqlite3").exists()


def test_report_with_no_human_appends_only_the_rendered_receipt(tmp_path, monkeypatch, capsys):
    log = []
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: ReportWorkflowy(log))
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork: ([], None))
    args = report_args(tmp_path, "No overlap.", human=None, no_human=True, route_kind="boom",
                       programs=[{"program_ap": "[ap:ROOT1]", "disposition": "engaged",
                                  "note": "the parser rewrite · asked the boom"}])
    assert oc_seat.cmd_report(args) == 0
    assert [verb for verb, _ in log] == ["append_note"]
    body = log[0][1]["text"]
    assert body.startswith(f"{RCPT}\nROUTE: BOOM · No overlap.\n")
    assert "Programs:\n- engaged [ap:ROOT1] · the parser rewrite · asked the boom" in body
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert len(lines) == 2
    assert lines[0] == f"✅ report appended → {RCPT} · no human child · {len(body.encode('utf-8'))} B"
    assert lines[1] == f"Final message: {RCPT} on line 1, then your account."
    assert "ROUTE: BOOM" not in out and "asked the boom" not in out
    with pytest.raises(SystemExit, match="or --no-human for a boom-only result"):
        oc_seat.cmd_report(report_args(tmp_path, "No overlap.", human=None))


@pytest.mark.parametrize("launched,name,renamed", [
    ([], "[ap:RCPT01] 🍴 Result · Use both #sift-programs--expand #prog-fork-result", None),
    ([{"id": "cc-c"}], "[ap:RCPT01] 🍴 Result · Use both #sift-programs--expand #prog-fork-result", "🚜 Forklift · Use both"),
    ([{"id": "cc-c"}], "[ap:RCPT01] Custom title #sift-programs--expand #prog-fork-result", "🚜 Forklift · Use both"),
    ([{"id": "cc-c"}], "[ap:RCPT01] 🍴 Result · Use both #sift-programs--expand", None),
    ([{"id": "cc-c"}], "[ap:RCPT01] 🚜 Forklift · Use both #prog-forklift", None)])
def test_report_retitles_a_result_page_once_its_fork_launched(tmp_path, monkeypatch, capsys, launched, name, renamed):
    log, asked = [], []
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: ReportWorkflowy(log, name))
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork: (asked.append(fork), (launched, None))[1])
    args = report_args(tmp_path, "No overlap.", programs=[
        {"program_ap": "[ap:ROOT2]", "disposition": "created",
         "note": "a new quick program for the parser · quick program; its worker; it needed an owner"}])
    assert oc_seat.cmd_report(args) == 0
    assert asked == [NEW]
    edits = [params for verb, params in log if verb == "edit"]
    assert edits == ([{"node_handle": RCPT, "name": renamed, "replace_emoji": True}] if renamed else [])
    tag_batches = [params for verb, params in log if verb == "batch"]
    assert tag_batches == ([{"operations": [
        {"handle": RCPT, "operation": "remove", "tags": [oc_seat.FORK_RESULT_TAG]},
        {"handle": RCPT, "operation": "add", "tags": [oc_seat.FORKLIFT_TAG]},
    ]}] if renamed else [])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert len(lines) == 2
    expected_head = f"✅ report appended → {RCPT} · human → [ap:HUMAN1] · "
    assert lines[0].startswith(expected_head)
    if renamed:
        assert f"retitled {renamed}" in lines[0]
    else:
        assert "retitled" not in lines[0]
    assert f"For the human → [ap:HUMAN1]" in lines[1] and "ROUTE: DONE" not in out


def test_a_failed_retitle_is_one_line_and_never_fails_the_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: ReportWorkflowy([]))
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork: (_ for _ in ()).throw(RuntimeError("host gone")))
    assert oc_seat.cmd_report(report_args(tmp_path, "No overlap.")) == 0
    err = capsys.readouterr().err
    assert f"⚠️ {RCPT} not retitled 🚜 Forklift (host gone)" in err
    assert oc_seat.retitle_launched(RCPT, "ROUTE: PROCEED\nno worker line") is None


@pytest.mark.parametrize("fork,receipt", [
    (NEW, "[ap:RCPTCC]"), ("ses_managerfork1", "[ap:RCPSES]"), ("agy-" + str(uuid.UUID(int=3)), "[ap:RCPTAGY]")])
def test_retitle_launched_uses_the_typed_session_across_cc_ses_and_agy(fork, receipt, monkeypatch):
    log, asked = [], []
    name = f"[ap:RCPT01] 🍴 Result · Use both #sift-programs--expand #prog-fork-result"
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: ReportWorkflowy(log, name))
    monkeypatch.setattr(oc_seat, "launched_conductors",
                        lambda sid: (asked.append(sid), ([{"id": "cc-conductor"}], None))[1])
    assert oc_seat.retitle_launched(receipt, "no prose, no Worker line", title="Use both",
                                    fork_session=fork) == "🚜 Forklift · Use both"
    assert asked == [fork]
    assert [params for verb, params in log if verb == "edit"] == [
        {"node_handle": receipt, "name": "🚜 Forklift · Use both", "replace_emoji": True}]


def test_fork_reads_waits_for_the_saved_groups_and_lists_one_line_per_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(oc_fork_packet, "PACKET_DIR", tmp_path)
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", NEW)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "fork-reads", "--max", "0"])
    assert oc_seat.main() == 2
    out = capsys.readouterr().out
    assert f"⚠️ not saved within 0 s: the routing and launch groups of {NEW}. Read them yourself: 🚦 PARALLEL PROGRAMS" in out
    assert "the launch doctrine went with its group" in out
    packet = oc_fork_packet.unavailable(oc_fork_packet.GROUPS, "fixture", {oc_fork_packet.LAUNCH_DOCTRINE: "Doctrine"})
    packet.save(NEW)
    for group, wanted in (("all", ("routing", "launch")), ("routing", ("routing",)), ("launch", ("launch",))):
        monkeypatch.setattr(sys, "argv", ["oc_seat.py", "fork-reads", "--group", group])
        assert oc_seat.main() == 0
        lines = capsys.readouterr().out.splitlines()
        assert [line.split(" · ")[0] for line in lines] == list(wanted)
        for line in lines:
            g = line.split(" · ")[0]
            path = tmp_path / f"{NEW}.{g}.md"
            assert line.startswith(f"{g} · {path} · {path.stat().st_size} B · ")
            assert "not gathered" in line and "its row in the file says how to read each" in line
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "fork-reads", "--fork", "ses_other", "--max", "0"])
    assert oc_seat.main() == 2 and "of ses_other" in capsys.readouterr().out
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID")
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "fork-reads"])
    assert oc_seat.main() == 1 and "takes --fork" in capsys.readouterr().err


def test_own_session_id_prefers_the_nearest_runtime(monkeypatch):
    assert oc_seat.own_session_id({"CC_CONTEXT_EXECUTION_ID": NEW}) == NEW
    assert oc_seat.own_session_id({"OPENCODE_SESSION_ID": "ses_x"}) == "ses_x"
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "opencode")
    assert oc_seat.own_session_id({"CC_CONTEXT_EXECUTION_ID": NEW, "OPENCODE_SESSION_ID": "ses_x"}) == "ses_x"
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "claude")
    assert oc_seat.own_session_id({"CC_CONTEXT_EXECUTION_ID": NEW, "OPENCODE_SESSION_ID": "ses_x"}) == NEW
    assert oc_seat.own_session_id({}) is None


@pytest.mark.parametrize("bell", ["auto", "launch", "program"])
def test_any_fork_takes_any_doorbell_and_the_hint_defaults_its_row(forking, monkeypatch, bell):
    seen = []
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (None, None))
    monkeypatch.setattr(oc_seat, "fork_wait", lambda fork, **k: (seen.append(k["doorbell"]), 0)[1])
    monkeypatch.setattr(sys, "argv", quick_argv("--doorbell", bell))
    assert oc_seat.main() == 0 and seen == [bell]
    set_call(forking, forklift=True)
    monkeypatch.setattr(sys, "argv", quick_argv("--forklift", row=None))
    assert oc_seat.main() == 0
    assert forking["started"][-1]["labels"]["row"] == "FORKLIFT.seed_launch"
    set_call(forking)
    monkeypatch.setattr(sys, "argv", quick_argv(row=None))
    with pytest.raises(SystemExit, match="--row"):
        oc_seat.main()


def test_the_call_lets_the_held_back_reads_finish_saving_before_it_returns(forking, monkeypatch, capsys):
    joins = []
    saver = SimpleNamespace(is_alive=lambda: True, join=lambda timeout=None: joins.append(timeout))
    monkeypatch.setattr(oc_fork_packet, "save_when_ready", lambda pending, fork_id, texts=None: saver)
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (None, None))
    monkeypatch.setattr(oc_seat, "fork_wait", lambda fork, **k: 0)
    monkeypatch.setattr(sys, "argv", quick_argv())
    assert oc_seat.main() == 0 and joins == [oc_fork_packet.FORK_PACKET_WAIT_S + 5]
    monkeypatch.setattr(sys, "argv", quick_argv("--doorbell", "none"))
    assert oc_seat.main() == 0 and len(joins) == 2
    assert "held-back reads before this call returns" in capsys.readouterr().out
