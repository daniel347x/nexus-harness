"""Fake-only checks of the boom's answering adapter (oc_view_answer); no native, model or Workflowy calls.

Run through WSL pytest from the worktree, selecting this file. A fake Workflowy, a fake seat (start, wait, resume,
its conversation) and a fake clock stand in for everything live; temporary files are the runner's tmp_path.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_backend  # noqa: E402
import oc_view_answer as answering  # noqa: E402
import oc_view_summary as summary  # noqa: E402
from oc_view_cache import tool_numbers  # noqa: E402

QUESTION = "Why did unit 3 change its approach, and what does the code do now?"
PROMPT = ("# Program [ap:PROG] · Gapless handoff\n\n## Bundle map\nChronological source evidence.\n\n"
          "### Card Purpose\nKeep the proxy's handoff gapless.\n\n### Other sources\n- [ap:MAP] · the Project Map\n\n"
          "## Gathered for this question\nWhat the gatherer brought from outside the packet.\n\n"
          "## Newest current Conductor / primary-worker material\nThe newest round.\n\n"
          "## Dan's summary focus (JSON string)\n" + json.dumps(QUESTION))
SID = "cc-11111111-2222-3333-4444-555555555555"
CLAUSE_TEXT = {"[ap:SIICV9]": "📁 Worker Clause · PROJECT MAP — FOR WORKERS\n\nRender the map in full.",
               "[ap:70F9IK]": "🔱 Worker Clause · SLICE CATALOG\n\nThe catalog is your file search.",
               "[ap:FUQ5BQ]": "🔦 Worker Clause · BEACON SLICE READS\n\nRead a slice headings-only first."}
LONG = "x" * 700


@pytest.fixture(autouse=True)
def quiet_environment(monkeypatch):
    for name in (answering.ANSWER_AGENT_ENV, "OC_VIEW_NO_CHINESE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        def __init__(self):
            self.now, self.sleeps = 0.0, []

        def time(self):
            return self.now

        async def sleep(self, seconds):
            self.sleeps.append(seconds)
            self.now += seconds

    fake = Clock()
    monkeypatch.setattr(answering, "_clock", fake.time)
    monkeypatch.setattr(answering, "_sleep", fake.sleep)
    return fake


def run_record(tmp_path, **changes):
    return {"runId": "boom-run-7", "target": "[ap:PROG]", "program": "01234567-89ab-cdef-0123-456789abcdef",
            "title": "Gapless handoff", "hint": QUESTION, "scratch": str(tmp_path / "run"),
            "gathererParent": "[ap:MGRDOCK]", "route": "direct", "job": "outside", "tools": tool_numbers("large"),
            "answerAgent": "quick-opus55-xhigh", "checkModel": "claude-haiku-5-5:xhigh", "noChinese": False, **changes}


def user(mid, text, at):
    return {"id": mid, "type": "user", "time": {"created": at}, "text": text}


def reply(mid, text="", *, at, tools=(), tokens=None, done=True):
    content = ([{"type": "text", "text": text}] if text else []) + [
        {"type": "tool", "name": name, "callID": f"{mid}-{n}", "state": {"status": "completed", "input": data}}
        for n, (name, data) in enumerate(tools)]
    message = {"id": mid, "type": "assistant", "content": content,
               "time": {"created": at, **({"completed": at + 500} if done else {})}}
    if tokens:
        message["tokens"] = {"input": tokens[0], "output": tokens[3], "reasoning": 0,
                             "cache": {"read": tokens[1], "write": tokens[2]}}
    return message


def notification(mid, at, text="A background task finished."):
    return {"id": mid, "type": "synthetic", "time": {"created": at}, "text": text}


class FakeWF:
    def __init__(self, unreadable=()):
        self.calls, self.unreadable, self.captured = [], set(unreadable), []

    async def call(self, family, verb, params=None):
        params = dict(params or {})
        self.calls.append((family, verb, params))
        if (family, verb) == ("node", "read"):
            if params["node_handle"] in self.unreadable:
                raise RuntimeError("the daemon does not answer")
            return f"[name: not editable] {params['node_handle']} {CLAUSE_TEXT[params['node_handle']]}"
        if (family, verb) == ("anchor", "point.capture"):
            handle = ["[ap:ANSWER1]", "[ap:INCHAT1]"][len(self.captured)]
            self.captured.append((params, handle))
            return json.dumps({"success": True, "detail": {"ap_id": handle}})
        raise AssertionError(f"unexpected Workflowy call {family}.{verb}")


class FakeSeat:
    """start_quick, wait_any and cmd_resume, the seat's conversation and its account, all in memory."""

    def __init__(self, monkeypatch, turn=(), *, completion=(), starts=(), waits=(), resume_code=0, sid=SID):
        self.sid, self.turn, self.completion = sid, list(turn), list(completion)
        self.outcomes, self.codes, self.resume_code = list(starts), list(waits), resume_code
        self.starts, self.waited, self.resumes, self.conversation = [], [], [], []
        self.on_announce = None
        monkeypatch.setattr(answering.seat, "start_quick", self.start_quick)
        monkeypatch.setattr(answering.seat, "wait_any", self.wait_any)
        monkeypatch.setattr(answering.seat, "cmd_resume", self.cmd_resume)
        monkeypatch.setattr(answering, "read_conversation", lambda sid: [dict(m) for m in self.conversation])
        host = SimpleNamespace(call=lambda *a, **kw: {
            "account": {"label": "personal"}, "context_windows": {"claude-opus-5-5": 1_000_000}})
        monkeypatch.setattr(oc_backend, "connect", lambda **kw: host)

    def start_quick(self, **kwargs):
        allocated = kwargs.pop("allocated", None)
        self.starts.append(kwargs)
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, BaseException):
            print(f"refused: {outcome}", flush=True)
            raise outcome
        if allocated:
            allocated(session=self.sid, socket=kwargs["socket"], agent=kwargs["agent"])
        print(f"⚡ QUICK WORKER {self.sid} · {kwargs['agent']} (anthropic/claude-opus-5-5#xhigh · Claude Code on Max) · "
              f"socket {kwargs['socket']}", flush=True)
        if self.on_announce:
            self.on_announce()
        first = (f"You are a QUICK WORKER (session {self.sid}). Your socket is {kwargs['socket']}: its note is your "
                 "prompt. Read it in full and follow it, as your instructions say.\n\n" + kwargs["attachment"])
        self.conversation = [user("u-first", first, 1_000_000), *self.turn]
        print("   first message u-first · acknowledged by Claude", flush=True)
        return self.sid

    def wait_any(self, sid, max_s, *, terminal=None):
        self.waited.append((sid, max_s))
        print("native wait diagnostic", flush=True)
        return self.codes.pop(0) if self.codes else 0

    def cmd_resume(self, args):
        self.resumes.append(args)
        print(f"📨 FOLLOW-UP sent to {args.sid} · socket {args.socket}", flush=True)
        self.conversation += [user("u-follow", f"FOLLOW-UP from your conductor (session {args.sid}). Then read your "
                                               f"current socket {args.socket} and follow it.", 9_000_000),
                              *self.completion]
        return self.resume_code


def events_recorder():
    events = []

    async def progress(**changes):
        events.append(changes)

    return events, progress


# ----------------------------------------------------------------------------- the agent choice

def test_the_agent_choice_defaults_warns_on_an_unknown_name_and_keeps_the_no_chinese_rule(monkeypatch, capsys):
    assert answering.answer_agent_choice(None) == answering.DEFAULT_ANSWER_AGENT == "quick-opus55-xhigh"
    assert capsys.readouterr().err == ""
    assert answering.answer_agent_choice("quick-no-such-agent") == "quick-opus55-xhigh"
    assert "'quick-no-such-agent' is not a registered quick agent; using quick-opus55-xhigh" in capsys.readouterr().err
    assert answering.answer_agent_choice("quick-sol61-high") == "quick-sol61-high"   # any registered quick agent
    monkeypatch.setenv(answering.ANSWER_AGENT_ENV, "quick-opus55-max")
    assert answering.answer_agent_choice(None) == "quick-opus55-max"
    assert answering.answer_agent_choice("quick-sol61-high") == "quick-sol61-high"   # the flag wins over its twin
    assert answering.answer_agent_choice("nonsense") == "quick-opus55-max"           # an unknown name: the env agent
    monkeypatch.setenv(answering.ANSWER_AGENT_ENV, "quick-mistyped")
    assert answering.answer_agent_choice(None) == "quick-opus55-xhigh"
    assert "'quick-mistyped' is not a registered quick agent" in capsys.readouterr().err
    monkeypatch.delenv(answering.ANSWER_AGENT_ENV)
    # The no-Chinese rule: an allow-listed choice stays; a Chinese-provider one warns and becomes the default.
    assert answering.answer_agent_choice("quick-ds41go-flash") == "quick-ds41go-flash"
    capsys.readouterr()
    assert answering.answer_agent_choice("quick-ds41go-flash", no_chinese=True) == "quick-opus55-xhigh"
    assert "not allowed under the no-Chinese rule; using quick-opus55-xhigh" in capsys.readouterr().err
    assert answering.answer_agent_choice("quick-sol61-high", no_chinese=True) == "quick-sol61-high"
    monkeypatch.setenv(answering.ANSWER_AGENT_ENV, "quick-sol61-high")
    assert answering.answer_agent_choice("quick-glm53sub-max", no_chinese=True) == "quick-sol61-high"


def test_the_seat_target_is_the_ceiling_plus_working_room_over_the_agents_window(monkeypatch):
    opus_window = answering.agent_window("quick-opus55-xhigh")
    assert opus_window is None  # before speaking to the native host, 1M is only a planning fallback
    assert answering.seat_target(opus_window, tool_numbers("large")["ceiling"]) == pytest.approx(0.525)
    assert answering.seat_target(opus_window, tool_numbers("small")["ceiling"]) == pytest.approx(0.24)
    grok_window = answering.agent_window("quick-grok47sub-xhigh")
    assert grok_window == 500_000  # its profile's own window
    assert answering.seat_target(grok_window, tool_numbers("medium")["ceiling"]) == pytest.approx(0.75)
    assert answering.seat_target(grok_window, tool_numbers("large")["ceiling"]) == 1.0  # never past it
    monkeypatch.setattr(answering.common, "catalog_window", lambda *a: 872_000)
    assert answering.agent_window("quick-sol61-high") == 872_000
    monkeypatch.setattr(answering.common, "catalog_window", lambda *a: 0)
    assert answering.agent_window("quick-sol61-high") is None


# ----------------------------------------------------------------------------- the brief and the attachment

def clauses():
    return [(handle, f"{handle} {text}") for handle, text in CLAUSE_TEXT.items()]


def test_the_brief_pastes_the_writers_rules_and_the_attachment_ends_with_the_question(tmp_path):
    prepared = answering.prepare_answer(run_record(tmp_path), PROMPT, clauses=clauses())
    brief, attachment = prepared["brief"], prepared["attachment"]
    # [ap:UZA2ED] tweak 1: SYSTEM and FOCUS_SYSTEM byte-identical, under their one line.
    assert summary.SYSTEM + summary.FOCUS_SYSTEM in brief
    line = ("These are the rules the boom's sealed writer follows; they apply to your answer. Their FOR · THE STORY "
            "SO FAR · STATUS shape is for a question about where the program stands; any other question is answered "
            "directly, as their last paragraph says.\n\n")
    assert line + summary.SYSTEM + summary.FOCUS_SYSTEM in brief
    # The attachment: the brief, the three clauses verbatim under their line, then the material, the question last.
    guidance = "\n\n".join(["## Tool guidance: three worker clauses, verbatim", answering.CLAUSES_LINE,
                            *(f"### {handle}\n\n{text}" for handle, text in clauses())])
    assert attachment == "\n\n".join([brief, guidance, "# The material", PROMPT])
    assert attachment.endswith("## Dan's summary focus (JSON string)\n" + json.dumps(QUESTION))
    positions = [attachment.index(f"{handle} {CLAUSE_TEXT[handle]}") for handle in answering.CLAUSES]
    assert positions == sorted(positions) and positions[0] > len(brief)
    assert not any(text in brief for text in CLAUSE_TEXT.values())   # the socket holds the brief only
    # The brief's parts (Appendix A).
    assert brief.startswith("You are a QUICK WORKER answering one question about one program for the boom, with "
                            "tools. Program: Gapless handoff ([ap:PROG]). Run boom-run-7.")
    assert "the program's whole deterministic packet (about " in brief and "rg -n" not in brief
    assert "under `## Gathered for this question`" in brief and "the newest Conductor messages in whole rounds" in brief
    assert "the earlier questions whose answers this one needs" not in brief   # no thread in this material
    assert answering.DAN_ON_ASKING in brief and "*semantic universe*" in brief and "It minimizes the tool calls." in brief
    launcher = str(Path(answering.__file__).resolve().with_name("oc.sh"))
    assert (f"bash {launcher} ask ‹id or \"[ap:PROG]\"› --max 540 --when-idle 300 --check-answer --check-model "
            "claude-haiku-5-5:xhigh <<'EOF'\n‹the question›\nEOF") in brief
    assert "I am the boom's answering agent for a question about this program; I only read." in brief
    assert f"`bash {launcher} steer \"[ap:PROG]\" --sid ‹id› --rules --file -`" in brief
    assert f"`bash {launcher} seat wait ‹id› --max 540`" in brief
    assert "Web lookups: only public references, never with program content in the query." in brief
    assert "**Never** write in Workflowy" in brief and "**What Dan reads.**" in brief
    # Written to the run's scratch as they were sent.
    assert Path(prepared["paths"]["brief"]).read_text(encoding="utf-8") == brief
    assert Path(prepared["paths"]["attachment"]).read_text(encoding="utf-8") == attachment
    assert prepared["paths"]["log"] == str(tmp_path / "run" / "answerer.log")


def test_the_rules_are_read_from_the_code_when_the_brief_is_built(tmp_path, monkeypatch):
    monkeypatch.setattr(summary, "SYSTEM", "A CHANGED SYSTEM RULE\n")
    monkeypatch.setattr(summary, "FOCUS_SYSTEM", "\nA CHANGED FOCUS RULE\n")
    brief = answering.prepare_answer(run_record(tmp_path), PROMPT, clauses=clauses())["brief"]
    assert "A CHANGED SYSTEM RULE\n\nA CHANGED FOCUS RULE\n" in brief


def test_the_brief_by_route_check_model_thread_and_the_no_chinese_rule(tmp_path):
    thread = PROMPT.replace("## Dan's summary focus", summary.THREAD_HEAD + "\n\n### Earlier question 1\n\n"
                            "## Dan's summary focus")
    gathered = run_record(tmp_path, route="gathered", job="select", packetPath="/mnt/c/tmp/run/packet.txt",
                          checkModel=None, noChinese=True)
    prepared = answering.prepare_answer(gathered, thread, clauses=clauses())
    brief = prepared["brief"]
    assert "a selection the gatherer made for this question (about " in brief
    assert "The whole packet is at /mnt/c/tmp/run/packet.txt; search it with `rg -n` before reaching for Workflowy." in brief
    assert prepared["paths"]["packet"] == "/mnt/c/tmp/run/packet.txt"
    assert "the earlier questions whose answers this one needs, whole" in brief
    assert "--max 540 --when-idle 300 --check-answer <<'EOF'" in brief and "--check-model" not in brief
    assert "No web lookups: this program is company-facing." in brief and "Web lookups: only public" not in brief
    company = answering.prepare_answer(run_record(tmp_path, target="[ap:SWSMP1]"), PROMPT, clauses=clauses())
    assert "No web lookups: this program is company-facing." in company["brief"]   # Sample Swarm, by its handle
    bare = PROMPT.replace("## Gathered for this question", "## Other").replace(
        "## Newest current Conductor / primary-worker material", "## Else")
    plain = answering.prepare_answer(run_record(tmp_path), bare, clauses=clauses())["brief"]
    assert "Gathered for this question" not in plain and "newest Conductor messages" not in plain


def test_the_chained_ask_resumes_the_paused_agent_with_force_and_pauses_it_without(tmp_path):
    """Piece 13's D2 ([ap:H2DCKG]): after the pause and the ask the agent is idle by construction, and a steer to an
    idle worker is refused without --force, so the resume steer carries it; the pause reaches a running agent."""
    brief = answering.prepare_answer(run_record(tmp_path), PROMPT, clauses=clauses())["brief"]
    launcher = str(Path(answering.__file__).resolve().with_name("oc.sh"))
    pause, resume = brief.split("I am the boom's answering agent", 1)[1].split("; resume it with ", 1)
    assert f"pause it with `bash {launcher} steer \"[ap:PROG]\" --sid ‹id› --rules --file -` saying *Pause:" in pause
    assert "--force" not in pause
    assert resume.startswith(f"`bash {launcher} steer \"[ap:PROG]\" --sid ‹id› --rules --force --file -` saying "
                             "*Continue your task exactly where you stopped*")


AUTHOR = "cc-aaaaaaaa-1111-2222-3333-444444444444"


def test_the_waiting_prompt_author_is_named_never_to_be_asked_or_paused(tmp_path):
    """K2 ([ap:IFKFO0] §5): the run's caller, a --prompt-author question's own session, is named in the brief and in
    the chained-ask request, and asking every other agent stays open; a caller outside the program (a Manager) is not
    within the agents' reach, so its brief is exactly as before."""
    run = run_record(tmp_path, callerSession=AUTHOR, callerRuntime="claude", promptAuthor=True,
                     row={"members": [{"id": "ses_worker"}], "conductors": [{"id": "cc-conductor"}]})
    brief = answering.prepare_answer(run, PROMPT, clauses=clauses())["brief"]
    paragraph = answering.waiting_paragraph(run)
    assert paragraph and brief.index(paragraph) < brief.index("**Work.**")
    assert paragraph.startswith(f"**Who is waiting on this answer.** `{AUTHOR}` (the program's prompt author) asked "
                                "this question and is waiting on your answer. Never ask it (`oc.sh ask`), and never ask "
                                "anyone, the Conductor included, to pause it or to ask it for you")
    assert '"the Conductor first" included. Ask the program\'s other agents as usual.' in paragraph
    assert "This question is the prompt author's" in paragraph and "Where this brief says Dan's question" in paragraph
    assert (f"> {AUTHOR} asked this question and is waiting on its answer: if ‹id› is that session, decline, and never "
            "pause it.") in brief
    assert "Ask the Conductor first" in brief  # everyone else stays askable
    plain = answering.prepare_answer(run_record(tmp_path / "plain"), PROMPT, clauses=clauses())["brief"]
    manager = run_record(tmp_path / "plain", callerSession="cc-manager", callerRuntime="claude",
                         row={"members": [{"id": "ses_worker"}]})
    assert answering.waiting_seats(manager) == [] and answering.waiting_paragraph(manager) == ""
    assert answering.prepare_answer(manager, PROMPT, clauses=clauses())["brief"] == plain
    assert "Who is waiting" not in plain and "waiting on its answer" not in plain


def test_a_program_session_that_asks_and_an_author_that_joins_are_both_waiting(tmp_path):
    run = run_record(tmp_path, callerSession="ses_conductor", callerRuntime="opencode",
                     row={"members": [{"id": "ses_conductor"}], "conductors": []},
                     joined=[{"session": "cc-author", "runtime": "claude", "promptAuthor": True},
                             {"session": "cc-manager", "runtime": "claude", "promptAuthor": False},
                             {"session": "cc-author", "runtime": "claude", "promptAuthor": True}])
    assert answering.waiting_seats(run) == [{"session": "ses_conductor", "promptAuthor": False},
                                            {"session": "cc-author", "promptAuthor": True}]
    paragraph = answering.waiting_paragraph(run)
    assert ("`ses_conductor` (one of the program's own sessions); and `cc-author` (the program's prompt author) asked "
            "this question and are waiting on your answer. Never ask them") in paragraph
    assert "This question is the prompt author's" not in paragraph  # the asker is the Conductor, not the author
    brief = answering.prepare_answer(run, PROMPT, clauses=clauses())["brief"]
    assert ("> ses_conductor, cc-author asked this question and are waiting on its answer: if ‹id› is one of them, "
            "decline") in brief
    # An author whose session could not be read is named by its role; the request has no id to give.
    unknown = run_record(tmp_path, promptAuthor=True)
    assert answering.waiting_seats(unknown) == [{"session": None, "promptAuthor": True}]
    assert "whose session id could not be read" in answering.waiting_paragraph(unknown)
    assert "decline, and never pause it" not in answering.prepare_answer(unknown, PROMPT, clauses=clauses())["brief"]
    # Dan joined the author's question: the author is still waiting, but the question is his now.
    assert "This question is the prompt author's" not in answering.waiting_paragraph(
        run_record(tmp_path, callerSession=AUTHOR, promptAuthor=True, humanJoined=True))


def test_an_agent_s_question_is_named_as_that_agent_s_in_the_briefs(tmp_path):
    """B2 ([ap:NO3P6I] §1.5): the prompt author's carve-out ("Where this brief says Dan's question, it means this one")
    covers every agent asker, inside reach or outside it; Dan's own question (his Manager, a fork, a terminal) leaves the
    brief exactly as before."""
    plain = answering.prepare_answer(run_record(tmp_path / "plain"), PROMPT, clauses=clauses())["brief"]
    outside = run_record(tmp_path / "outside", callerSession="cc-worker", callerRuntime="claude",
                         asker={"kind": "worker", "session": "cc-worker", "program": "[ap:OTHER1]", "own": False})
    paragraph = answering.waiting_paragraph(outside)
    assert paragraph == ("**Who asked.** This question was asked by a worker from outside this program, not by Dan: "
                         "where this brief says Dan's question, it means this one; answer it as fully as you would answer "
                         "Dan, since it stays in the program's question history beside his.")
    brief = answering.prepare_answer(outside, PROMPT, clauses=clauses())["brief"]
    assert brief.index(paragraph) < brief.index("**Work.**") and "Who is waiting" not in brief
    own = run_record(tmp_path / "own", callerSession="ses_conductor", callerRuntime="opencode",
                     row={"members": [], "conductors": [{"id": "ses_conductor"}]},
                     asker={"kind": "conductor", "session": "ses_conductor", "program": "[ap:PROG]", "own": True})
    within = answering.waiting_paragraph(own)
    assert within.startswith("**Who is waiting on this answer.** `ses_conductor` (one of the program's own sessions)")
    assert within.endswith(" Ask the program's other agents as usual. This question was asked by a Conductor of this "
                           "program, not by Dan: where this brief says Dan's question, it means this one; answer it as "
                           "fully as you would answer Dan, since it stays in the program's question history beside his.")
    for dans in ({"kind": "manager"}, {"kind": "fork"}, {"kind": "unknown"}, None):
        run = run_record(tmp_path / "plain", callerSession="cc-manager", callerRuntime="claude",
                         **({"asker": {**dans, "session": "cc-manager", "program": None, "own": False}} if dans else {}))
        assert answering.waiting_paragraph(run) == ""
        assert answering.prepare_answer(run, PROMPT, clauses=clauses())["brief"] == plain
    # Dan joined a prompt author's question: his, though its asker says prompt_author.
    joined = run_record(tmp_path / "joined", callerSession=AUTHOR, promptAuthor=True, humanJoined=True,
                        asker={"kind": "prompt_author", "session": AUTHOR, "program": "[ap:PROG]", "own": True})
    assert "not by Dan" not in answering.waiting_paragraph(joined)
    assert "This question is the prompt author's" not in answering.waiting_paragraph(joined)


def test_an_unreadable_clause_keeps_a_line_saying_so(tmp_path):
    read = asyncio.run(answering.read_clauses(FakeWF(unreadable={"[ap:70F9IK]"})))
    assert [handle for handle, _ in read] == list(answering.CLAUSES)
    assert read[0][1] == f"[ap:SIICV9] {CLAUSE_TEXT['[ap:SIICV9]']}"           # the tool's marker dropped, else verbatim
    assert read[1][1].startswith("[ap:70F9IK] could not be read now (the daemon does not answer); read it yourself")


# ----------------------------------------------------------------------------- the capture

def test_the_capture_takes_every_text_after_the_boom_input_with_claude_replies_coalesced():
    messages = [
        user("u-earlier", "an earlier prompt", 1),
        reply("msg_0", "before the boom's input", at=2),
        user("u-first", "Your socket is [ap:ANSWER1] …", 10),
        reply("msg_A", "First half of one response.", at=11, tools=[("Bash", {"command": "ls"})]),
        notification("n-1", 12),                                    # a task's return: a step, never a boundary
        reply("msg_A", "Second half of the same response.", at=13),  # the same provider message id
        reply("msg_B", at=14, tools=[("mcp__workflowy__node", {"verb": "read"})]),   # a tool call, no text
        reply("msg_C", "The final answer.", at=15),
        user("u-steer", "a steer", 16),                             # the next genuine prompt ends it
        reply("msg_D", "after the steer", at=17)]
    assert answering.capture_texts(messages, "u-first") == [
        "First half of one response.\nSecond half of the same response.", "The final answer."]
    assert answering.capture_texts(messages, "u-earlier") == ["before the boom's input"]
    assert answering.capture_texts(messages, "u-missing") == []
    assert answering.own_input(messages, "[ap:ANSWER1]") == "u-first"
    assert answering.own_input(messages, "[ap:NOWHERE]") == "u-earlier"
    assert answering.own_input(messages, "[ap:NOWHERE]", last=True) == "u-steer"
    assert len(messages[3]["content"]) == 2   # the history itself is not changed


def test_the_capture_reads_an_opencode_history_through_its_own_wake_turns():
    messages = [
        user("msg_q", "Your socket is [ap:ANSWER1] …", 10),
        reply("msg_1", "Looking at the code first.", at=11, tools=[("bash", {"command": "rg -n x"})]),
        reply("msg_2", "Started a background search; it reports back.", at=12),
        {"id": "idle-1", "type": "idle", "time": {"created": 13}},          # the turn ended ...
        notification("syn-1", 14, "the background shell finished"),        # ... and its own task woke it
        reply("msg_3", "The answer, after the wake turn.", at=15),
        {"id": "idle-2", "type": "idle", "time": {"created": 16}},
        user("msg_x", "someone else's prompt", 17),
        reply("msg_4", "not part of the answer", at=18)]
    assert answering.capture_texts(messages, "msg_q") == [
        "Looking at the code first.", "Started a background search; it reports back.", "The answer, after the wake turn."]


# ----------------------------------------------------------------------------- one build, end to end

def long_turn():
    bash = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
    return [reply("msg_A", "Reading the unit's FINAL first. " + "a" * 300, at=1_010_000, tokens=(10, 1000, 200, 30),
                  tools=[("Bash", {"command": f"{bash} ask \"[ap:PROG]\" --max 540 --when-idle 300 --check-answer <<'EOF'\nWhy?\nEOF"})]),
            reply("msg_B", "The Conductor answered; checking the code. " + "b" * 300, at=1_020_000,
                  tokens=(5, 1200, 100, 40), tools=[("Bash", {"command": f"{bash} ask --wait-on msg_123"}),
                                                    ("mcp__workflowy__beacon", {"verb": "snippet"})]),
            notification("n-1", 1_030_000),
            reply("msg_C", "Unit 3 changed its approach because the proxy dropped frames. " + "c" * 300,
                  at=1_040_000, tokens=(2, 1300, 50, 50))]


def test_usage_is_summed_and_tool_calls_and_asks_are_counted_from_the_transcript():
    turn = long_turn()
    turn.insert(1, reply("msg_A", "", at=1_010_400, tokens=(11, 1001, 201, 31)))   # the same response, its last usage
    assert answering.seat_usage([user("u-first", "…", 1_000_000), *turn]) == {
        "usage": {"input": 18, "cacheRead": 3501, "cacheWrite": 351, "output": 121},
        "modelCalls": 3, "peakInputTokens": 1352, "toolCalls": 3, "asks": 1}
    opencode = {**reply("msg_O", "x", at=1), "tokens": {"input": 3, "output": 4, "reasoning": 5,
                                                         "cache": {"read": 6, "write": 7}}}
    assert answering.seat_usage([opencode])["usage"] == {"input": 3, "cacheRead": 6, "cacheWrite": 7, "output": 9}


def test_one_call_starts_one_programless_seat_and_returns_every_message_labelled(tmp_path, monkeypatch, capsys, clock):
    wf, (events, progress) = FakeWF(), events_recorder()
    seat = FakeSeat(monkeypatch, long_turn(), waits=(2, 2, 0))
    seat.on_announce = lambda: events.append({"announced": True})
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=wf, progress=progress))
    assert result["status"] == "ready" and result["error"] is None
    texts = [message["content"][0]["text"] for message in long_turn() if message["type"] == "assistant"]
    assert result["text"] == ("*assistant message 0*\n\n" + texts[0] + "\n\n*assistant message 1*\n\n" + texts[1]
                              + "\n\n*assistant message final*\n\n" + texts[2])
    brief = (tmp_path / "run" / "answer-brief.md").read_text(encoding="utf-8")
    attachment = (tmp_path / "run" / "answer-first-message.md").read_text(encoding="utf-8")
    # The seat: one, programless, the boom's launcher and row, the target for the default size, the material inline.
    assert seat.starts == [{"agent": "quick-opus55-xhigh", "socket": "[ap:ANSWER1]", "program": None,
                            "parent_seat": None, "lookup_conductor": False, "map_handles": [],
                            "title": "Boom answer · Gapless handoff", "launcher": "oc_view.answer",
                            "default_row": "MGR_TOOL.boom", "target": pytest.approx(0.525), "attachment": attachment}]
    assert attachment.startswith(brief) and attachment.endswith(PROMPT)
    # Workflowy: the three clauses read once, then the socket under the receipt Dock, holding the brief only.
    assert [call[2]["node_handle"] for call in wf.calls if call[:2] == ("node", "read")] == list(answering.CLAUSES)
    assert all(call[2]["max_lines"] == 0 for call in wf.calls if call[:2] == ("node", "read"))
    assert [params for params, _ in wf.captured] == [{"parent_handle": "[ap:MGRDOCK]", "content": brief,
                                                      "name": "🧰 Boom answer · Gapless handoff", "ap_id": "auto"}]
    # The receipt: summarizing first, the socket, then the session id before the start returned.
    assert events[0] == {"phase": "summarizing", "answerAgent": "quick-opus55-xhigh"}
    assert events[1] == {"answerSocket": "[ap:ANSWER1]"}
    assert events[2] == {"answerSessionId": SID} and events[3] == {"announced": True} and len(events) == 4
    assert seat.waited == [(SID, 540)] * 3 and seat.resumes == []
    assert capsys.readouterr() == ("", "")
    log = (tmp_path / "run" / "answerer.log").read_text(encoding="utf-8")
    assert "⚡ QUICK WORKER" in log and "native wait diagnostic" in log
    # Usage summed, peak and window recorded, and tools and asks counted (a --wait-on is not a new ask).
    usage = {"input": 17, "cacheRead": 3500, "cacheWrite": 350, "output": 120}
    assert result["answerer"] == {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "effort": "xhigh",
                                  "sessionId": SID, "socket": "[ap:ANSWER1]", "toolCalls": 3, "asks": 1,
                                  "messages": 3, "completionTurn": False, "seconds": 40.5, "usage": usage,
                                  "modelCalls": 3, "peakInputTokens": 1352, "contextWindowTokens": 1_000_000,
                                  "noChinese": False}
    assert result["usage"] == {**usage, "input_tokens": 17, "output_tokens": 120, "cache_read_input_tokens": 3500,
                               "cache_creation_input_tokens": 350}
    assert (result["model"], result["effort"], result["account"], result["cached"]) == (
        "claude-opus-5-5", "xhigh", "personal", False)
    assert result["seconds"] == 40.5 and isinstance(result["at"], float)
    assert set(summary.summary_result("unavailable")) <= set(result)   # summarize_one's shape, plus answerer


def test_a_single_text_is_the_answer_as_it_is(tmp_path, monkeypatch, clock):
    seat = FakeSeat(monkeypatch, [reply("msg_A", "The whole answer. " + LONG, at=1_000_100)])
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["text"] == "The whole answer. " + LONG and result["answerer"]["messages"] == 1
    assert len(seat.starts) == 1


def test_the_target_follows_the_runs_size(tmp_path, monkeypatch, clock):
    seat = FakeSeat(monkeypatch, [reply("msg_A", LONG, at=1_000_100)])
    asyncio.run(answering.answer(run_record(tmp_path, tools=tool_numbers("medium")), PROMPT, wf=FakeWF()))
    assert seat.starts[0]["target"] == pytest.approx(0.375)


def test_the_no_chinese_rule_is_applied_again_whatever_the_run_asked_for(tmp_path, monkeypatch, capsys, clock):
    seat = FakeSeat(monkeypatch, [reply("msg_A", LONG, at=1_000_100)])
    result = asyncio.run(answering.answer(run_record(tmp_path, noChinese=True, answerAgent="quick-ds41go-flash"),
                                          PROMPT, wf=FakeWF()))
    assert seat.starts[0]["agent"] == "quick-opus55-xhigh" and result["answerer"]["noChinese"] is True
    assert "No web lookups: this program is company-facing." in seat.starts[0]["attachment"]
    assert capsys.readouterr().err == ""   # the warning went to the seat's log
    assert "not allowed under the no-Chinese rule" in (tmp_path / "run" / "answerer.log").read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- the whole-capture guard

def test_under_600_characters_one_completion_turn_follows_and_its_texts_are_the_answer(tmp_path, monkeypatch, clock):
    wf, (events, progress) = FakeWF(), events_recorder()
    seat = FakeSeat(monkeypatch, [reply("msg_A", "Done: the answer is in my socket.", at=1_000_100)],
                    completion=[reply("msg_Z", "The whole answer, in chat. " + LONG, at=9_000_100)])
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=wf, progress=progress))
    assert result["status"] == "ready" and result["text"] == "The whole answer, in chat. " + LONG
    assert clock.sleeps == [2]   # one more look at the transcript before the completion turn
    params, child = wf.captured[1]
    assert (params["parent_handle"], child) == ("[ap:ANSWER1]", "[ap:INCHAT1]")
    assert params["content"].startswith(answering.COMPLETION)
    assert params["name"] == "✍️ Boom answer · in chat · Gapless handoff"
    [args] = seat.resumes
    assert (args.sid, args.socket, args.no_wait, args.force, args.timeout) == (SID, "[ap:INCHAT1]", True, True, 540)
    assert {"answerCompletionSocket": "[ap:INCHAT1]"} in events
    assert result["answerer"]["completionTurn"] is True and result["answerer"]["messages"] == 1
    assert len(seat.starts) == 1 and len(seat.waited) == 2
    assert "written in a completion turn" in answering.answerer_line(result["answerer"])


def test_no_text_even_after_the_completion_turn_fails_the_build(tmp_path, monkeypatch, clock):
    FakeSeat(monkeypatch, [reply("msg_A", at=1_000_100, tools=[("Bash", {"command": "ls"})])],
             completion=[reply("msg_Z", at=9_000_100, tools=[("Bash", {"command": "ls"})])])
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["status"] == "unavailable" and result["text"] is None
    assert result["error"] == "the answering agent wrote no text in chat, even after the completion turn"
    assert result["answerer"]["completionTurn"] is True and result["answerer"]["sessionId"] == SID


def test_a_refused_completion_turn_fails_the_build(tmp_path, monkeypatch, clock):
    FakeSeat(monkeypatch, [reply("msg_A", "short", at=1_000_100)], resume_code=3)
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["error"] == "the answering agent did not take the completion turn (resume exit 3)"


def test_an_exact_partial_marker_on_the_final_reply_skips_the_completion_turn(tmp_path, monkeypatch, clock):
    seat = FakeSeat(monkeypatch, [reply("msg_A", "Checking sources.", at=1_000_100),
                                reply("msg_B", "## PARTIAL\nI checked desktop, not phone.", at=1_000_900)])
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["status"] == "ready" and result["answerer"]["partialReason"] == "unchecked"
    assert result["text"].startswith("Partial answer — Important work remains unchecked.\n\n")
    assert result["text"].endswith("I checked desktop, not phone.") and "## PARTIAL" not in result["text"]
    assert seat.resumes == [] and clock.sleeps == []
    assert "`## PARTIAL`" in seat.starts[0]["attachment"]


@pytest.mark.parametrize("last", ["The complete answer. ", "## PARTIAL is not an exact marker. "])
def test_a_progress_marker_and_an_inexact_marker_do_not_label_the_answer(tmp_path, monkeypatch, clock, last):
    FakeSeat(monkeypatch, [reply("msg_A", "## PARTIAL\nI am still looking.", at=1_000_100,
                                tools=[("Bash", {"command": "ls"})]),
                          reply("msg_B", last + LONG, at=1_000_900)])
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["status"] == "ready" and "partialReason" not in result["answerer"]
    assert result["text"].endswith(last + LONG)


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("text", ["The verified cause is X.", ""])
def test_a_native_length_stop_requires_its_own_reply_text(tmp_path, monkeypatch, clock, backend, text):
    seat = FakeSeat(monkeypatch, [reply("msg_A", "Earlier progress. " + LONG, at=1_000_100),
                                {**reply("msg_B", text, at=1_000_900), "finish": "length"}],
                    sid=SID if backend == "claude" else "ses_length")
    run = run_record(tmp_path)
    if backend == "opencode":
        def wait(sid, maximum, *, terminal):
            terminal.update(inputId="u-first", replyId="msg_B", finish="length")
            return seat.wait_any(sid, maximum)
        monkeypatch.setattr(answering.seat, "wait_any", wait)
        monkeypatch.setattr(answering.common, "oc_session", lambda sid: {"account": "personal"})
        run["answerAgent"] = "quick-grok47sub-xhigh"
    result = asyncio.run(answering.answer(run, PROMPT, wf=FakeWF()))
    if text:
        assert result["status"] == "ready" and result["answerer"]["partialReason"] == "length"
        assert result["text"].startswith("Partial answer — The reply hit its length limit.\n\n")
        assert result["text"].endswith(text)
    else:
        assert result["status"] == "unavailable" and result["text"] is None
        assert result["error"] == "No new answer: the reply hit its length limit before returning any answer text"
    assert seat.resumes == [] and clock.sleeps == []


@pytest.mark.parametrize("code", [0, 4])
def test_a_confirmed_failure_does_not_publish_earlier_chat(tmp_path, monkeypatch, clock, code):
    seat = FakeSeat(monkeypatch, [reply("msg_A", "Earlier progress. " + LONG, at=1_000_100)], waits=[code])

    def wait(sid, maximum, *, terminal):
        assert terminal["socket"] == "[ap:ANSWER1]"
        terminal["reason"] = "context window exceeded"
        return seat.wait_any(sid, maximum)
    monkeypatch.setattr(answering.seat, "wait_any", wait)
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["status"] == "unavailable" and result["text"] is None
    assert result["error"] == "No new answer: context window exceeded"
    assert seat.resumes == [] and clock.sleeps == []


# ----------------------------------------------------------------------------- start refusals, on a fake clock

def cap():
    return oc_backend.SeatError("⛔ the Claude seat cap is full (50 of 50)", oc_backend.EXIT_CAP)


def test_the_seat_cap_is_retried_every_30_seconds_and_then_the_seat_starts(tmp_path, monkeypatch, clock):
    wf, (events, progress) = FakeWF(), events_recorder()
    seat = FakeSeat(monkeypatch, [reply("msg_A", LONG, at=1_000_100)], starts=(cap(), cap()))
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=wf, progress=progress))
    assert result["status"] == "ready" and len(seat.starts) == 3 and clock.sleeps == [30, 30]
    assert {start["socket"] for start in seat.starts} == {"[ap:ANSWER1]"} and len(wf.captured) == 1
    notes = [event["answerNote"] for event in events if "answerNote" in event]
    assert notes == [f"waiting for a free Claude seat (the seat cap is full): attempt {n}, again every 30 s for up "
                     "to 10 minutes" for n in (1, 2)]


def test_a_seat_cap_full_for_ten_minutes_fails_like_a_quota_refusal(tmp_path, monkeypatch, clock):
    seat = FakeSeat(monkeypatch, starts=[cap() for _ in range(40)])
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["status"] == "unavailable"
    assert result["error"] == "the Claude seat cap stayed full for 10 minutes (21 attempts): no answering agent started"
    assert len(seat.starts) == 21 and clock.sleeps == [30] * 20 and clock.now == 600
    assert (result["model"], result["effort"]) == ("claude-opus-5-5", "xhigh")


def test_the_quota_refusal_fails_at_once(tmp_path, monkeypatch, clock):
    quota = oc_backend.SeatError("⛔ the Max quota is at 98% of the week: nothing started", oc_backend.EXIT_QUOTA)
    seat = FakeSeat(monkeypatch, starts=[quota])
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["status"] == "unavailable" and len(seat.starts) == 1 and clock.sleeps == []
    assert result["error"] == "⛔ the Max quota is at 98% of the week: nothing started"


@pytest.mark.parametrize("code", [4, 5])
def test_a_wait_that_needs_attention_or_is_unknown_fails_the_build(tmp_path, monkeypatch, clock, code):
    FakeSeat(monkeypatch, [reply("msg_A", LONG, at=1_000_100)], waits=(2, code))
    result = asyncio.run(answering.answer(run_record(tmp_path), PROMPT, wf=FakeWF()))
    assert result["error"] == f"the answering agent {SID} could not be collected (native wait exit {code})"


# ----------------------------------------------------------------------------- an owner restarted mid-answer

def test_a_run_that_names_its_seat_is_collected_never_started_again(tmp_path, monkeypatch, clock):
    wf, (events, progress) = FakeWF(), events_recorder()
    seat = FakeSeat(monkeypatch)
    seat.conversation = [user("u-first", "Your socket is [ap:ANSWER1] …", 1_000_000), *long_turn()]
    run = run_record(tmp_path, answerSessionId=SID, answerSocket="[ap:ANSWER1]")
    result = asyncio.run(answering.answer(run, PROMPT, wf=wf, progress=progress))
    assert result["status"] == "ready" and result["text"].startswith("*assistant message 0*\n\nReading the unit's FINAL")
    assert seat.starts == [] and wf.calls == [] and seat.waited == [(SID, 540)]
    assert events == [{"phase": "summarizing", "answerAgent": "quick-opus55-xhigh"}]
    assert result["answerer"]["sessionId"] == SID and result["answerer"]["socket"] == "[ap:ANSWER1]"


def test_a_restart_after_the_completion_prompt_collects_that_turn(tmp_path, monkeypatch, clock):
    seat = FakeSeat(monkeypatch)
    seat.conversation = [user("u-first", "Your socket is [ap:ANSWER1] …", 1_000_000),
                         reply("msg_A", "short", at=1_000_100),
                         user("u-follow", "read your current socket [ap:INCHAT1] and follow it", 2_000_000),
                         reply("msg_Z", "The answer in chat.", at=2_000_100)]
    run = run_record(tmp_path, answerSessionId=SID, answerSocket="[ap:ANSWER1]", answerCompletionSocket="[ap:INCHAT1]")
    result = asyncio.run(answering.answer(run, PROMPT, wf=FakeWF()))
    assert result["text"] == "The answer in chat." and seat.resumes == [] and result["answerer"]["completionTurn"]


# ----------------------------------------------------------------------------- the provenance line

def test_the_answerer_line_names_the_model_spend_and_rules():
    answerer = {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "effort": "xhigh", "toolCalls": 9,
                "asks": 2, "seconds": 660, "usage": {"input": 40_000, "cacheRead": 2_000_000, "cacheWrite": 60_000,
                                                     "output": 9_200}}
    assert answering.answerer_line(answerer) == ("🧰 Answer · claude-opus-5-5:xhigh (quick-opus55-xhigh) on Max · 9 tool "
                                                 "calls · 2 asks · 11 min · context in use: largest single call not "
                                                 "recorded · total input: 2.1M tokens summed over all model calls · 9K out")
    other = {**answerer, "model": "xai/grok-4.7", "agent": "quick-grok47sub-xhigh", "toolCalls": 1, "asks": 1,
             "seconds": 45, "completionTurn": True, "noChinese": True, "modelCalls": 8, "peakInputTokens": 300_000}
    assert answering.answerer_line(other) == (
        "🧰 Answer · xai/grok-4.7:xhigh (quick-grok47sub-xhigh) on OpenCode · 1 tool call · 1 ask · 45 s · "
        "context in use: 300K input tokens (largest single call) · total input: 2.1M tokens summed over all 8 model "
        "calls · 9K out · written in a completion turn (its first turn put almost nothing in chat) · "
        "no Chinese model (the no-Chinese rule)")


def test_the_header_separates_peak_context_from_total_input_across_calls():
    inputs = [142_000, 144_000, 155_192, 141_000, 145_000, 147_000, 146_000, 143_000, 141_987]
    spend = answering.seat_usage([
        reply(f"msg_{i}", at=i, tokens=(100, total - 300, 200, 16_636 if i == 8 else 0))
        for i, total in enumerate(inputs)
    ])
    assert (spend["modelCalls"], spend["peakInputTokens"]) == (9, 155_192)
    answerer = {**spend, "model": "claude-opus-5-5", "agent": "quick-opus55-xhigh", "effort": "xhigh",
                "seconds": 300, "toolCalls": 10, "asks": 1, "contextWindowTokens": 1_000_000}
    prefix = "🧰 Answer · claude-opus-5-5:xhigh (quick-opus55-xhigh) on Max · 10 tool calls · 1 ask · 5 min · "
    assert answering.answerer_line(answerer) == (
        prefix + "context in use: 155K input tokens (largest single call; 15.5% of a 1.0M window) · "
        "total input: 1.3M tokens summed over all 9 model calls · 17K out")
    old = {k: v for k, v in answerer.items() if k not in ("modelCalls", "peakInputTokens", "contextWindowTokens")}
    assert answering.answerer_line(old) == (
        prefix + "context in use: largest single call not recorded · total input: 1.3M tokens summed over all model "
        "calls · 17K out")
