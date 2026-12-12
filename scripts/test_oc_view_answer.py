"""Fake-only checks of the boom's file-backed answering adapter (oc_view_answer); no native, model or Workflowy calls.

Run through scripts/run_tests.sh, selecting this file. A fake Workflowy, a fake seat (its claimed start, typed turn
ends, nudge resume, conversation and account) and the owner's own receipt behaviour stand in for everything live;
temporary files are the runner's tmp_path. The shared table is oc_view_research.seat_lifecycle's; this file is the
answerer's face of it: a nonblank answer.md is the answer, unchecked.md marks it partial and is shown verbatim, chat
(its words, its size, its markers) and provider wording decide nothing, one same-seat nudge and one fallback, and
seats claimed before a start are adopted after a restart.
"""
from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_backend  # noqa: E402
import oc_view_answer as answering  # noqa: E402
import oc_view_research as research  # noqa: E402
import oc_view_summary as summary  # noqa: E402
from oc_view_cache import tool_numbers  # noqa: E402
from seat_turn import TurnEnd  # noqa: E402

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


def transcript():
    """The seat's conversation: the boom's first input at 1_000_000, then the long turn (40.5 s, 3 calls, 3 tools)."""
    return [user("u-first", "Your socket is [ap:CAPT0]: its note is your prompt.", 1_000_000), *long_turn()]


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
            handle = f"[ap:CAPT{len(self.captured)}]"
            self.captured.append((params, handle))
            return json.dumps({"success": True, "detail": {"ap_id": handle}})
        raise AssertionError(f"unexpected Workflowy call {family}.{verb}")


class Plan:
    """One answering rung as the fakes need it: its scripted turn ends, its files, start error and nudge.

    `script` is one (native wait exit or "gone", typed phase) pair per wait, in order. `answer`/`unchecked` are the
    files written when the seat starts (None leaves a file absent, "" writes an empty file). `nudge` is the
    (answer, unchecked) the nudge's turn writes; `nudge_code` is what the resume returns."""

    def __init__(self, script=((0, "done"),), *, answer=None, unchecked=None, start_error=None, error=None,
                 reasons=(), nudge=None, nudge_code=0, sid=None):
        self.script, self.answer, self.unchecked = [tuple(step) for step in script], answer, unchecked
        self.start_error, self.error, self.reasons = start_error, dict(error or {}) or None, tuple(reasons)
        self.nudge, self.nudge_code, self.sid = nudge, nudge_code, sid


class FakeAnswerSeat:
    """start_quick, wait_any, turn_end, cmd_resume, socket adoption, the conversation and the host account, in memory.

    The start records the claim the receipt held just before it began, calls `allocated(session=…, socket=…,
    agent=…)` as the native starter does, then writes the seat's files: identity is on the receipt before the
    deliverable exists, as in production. A typed end is a real seat_turn.TurnEnd; no script left fails loudly."""

    def __init__(self, monkeypatch, run, plans, *, conversation=()):
        self.run, self.plans, self.conversation = run, list(plans), list(conversation)
        self.starts, self.waited, self.resumes, self.adopts = [], [], [], []
        self.at_start, self.persisted_session, self.plan_of, self.last = [], [], {}, {}
        self.allocated_kwargs = []
        self.adopt = None
        monkeypatch.setattr(answering.seat, "start_quick", self.start_quick)
        monkeypatch.setattr(answering.seat, "wait_any", self.wait_any)
        monkeypatch.setattr(answering.seat, "cmd_resume", self.cmd_resume)
        monkeypatch.setattr(answering, "read_conversation", lambda sid: [dict(m) for m in self.conversation])
        monkeypatch.setattr(research, "turn_end", self.turn_end)
        monkeypatch.setattr(research, "_session_on_socket", self.session_on_socket)
        host = SimpleNamespace(call=lambda *a, **kw: {
            "account": {"label": "personal"}, "context_windows": {"claude-opus-5-5": 1_000_000}})
        monkeypatch.setattr(oc_backend, "connect", lambda **kw: host)

    def start_quick(self, **kwargs):
        row = self.run["seats"]["answerer"][-1]
        index = row["rung"]                     # the plan is the rung's, in rung order
        plan = self.plans[index] if index < len(self.plans) else Plan()
        self.at_start.append({"session": row.get("session"), "startedAt": row.get("startedAt"),
                              "deliverable": row.get("deliverable")})
        self.starts.append({key: value for key, value in kwargs.items() if key != "allocated"})
        if plan.start_error is not None:
            raise plan.start_error
        sid = plan.sid or (SID if index == 0 else f"cc-{index + 1}0000000-1111-2222-3333-444444444444")
        self.plan_of[sid] = index
        if kwargs.get("allocated"):
            kwargs["allocated"](session=sid, socket=kwargs["socket"], agent=kwargs["agent"])
            self.allocated_kwargs.append({"session": sid, "socket": kwargs["socket"], "agent": kwargs["agent"]})
        self.persisted_session.append(self.run["seats"]["answerer"][-1].get("session"))
        self.write(index, plan.answer, plan.unchecked)
        print(f"⚡ QUICK WORKER {sid} · {kwargs['agent']}", flush=True)
        return sid

    def write(self, index, answer, unchecked):
        row = self.run["seats"]["answerer"][index]
        if answer is not None:
            Path(row["deliverable"]).write_text(answer, encoding="utf-8")
        if unchecked is not None:
            Path(row["unchecked"]).write_text(unchecked, encoding="utf-8")

    def wait_any(self, sid, seconds):
        self.waited.append((sid, seconds))
        index = self.plan_of.setdefault(sid, 0)      # an adopted seat is its row's plan
        script = self.plans[index].script if index < len(self.plans) else []
        if not script:  # pytest.fail is a BaseException: it escapes the lifecycle's catch and fails at once
            pytest.fail(f"the fake seat {sid} has no scripted turn left")
        code, phase = script.pop(0)
        plan = self.plans[index]
        self.last[sid] = phase if isinstance(phase, TurnEnd) else TurnEnd(phase=phase, error=plan.error,
                                                                           reasons=plan.reasons)
        if code == "gone":
            raise SystemExit("the session no longer exists")
        return code

    def turn_end(self, sid):
        if sid not in self.last:
            pytest.fail(f"the fake seat {sid} was never waited on")
        return self.last[sid]

    def cmd_resume(self, args):
        self.resumes.append(vars(args))
        index = self.plan_of.get(args.sid, 0)
        plan = self.plans[index]
        if plan.nudge is not None:
            self.write(index, *plan.nudge)
        return plan.nudge_code

    def session_on_socket(self, row):
        self.adopts.append(row["socket"])
        found = self.adopt(row) if callable(self.adopt) else self.adopt
        if found:
            self.plan_of.setdefault(found, row["rung"])
        return found


class BoomAnswer:
    """One answerer run under the owner's receipt behaviour: every progress save merges, then REPLACES run's contents
    (oc_view_run._save_run's run.clear()/run.update()), so a test proves the lifecycle survives the real owner."""

    def __init__(self, tmp_path, monkeypatch, plans, *, choices=("quick-opus55-xhigh",), run=None, conversation=None):
        self.run = run if run is not None else run_record(tmp_path, seatChoices={"answerer": list(choices)})
        # The owner resolves and saves each role's plan before any seat work, so the answerer always finds one.
        self.run.setdefault("seatChoices", {}).setdefault("answerer", [self.run.get("answerAgent")
                                                                      or "quick-opus55-xhigh"])
        self.wf, self.events, self.receipts, self.receipt = FakeWF(), [], [], None
        self.seat = FakeAnswerSeat(monkeypatch, self.run, plans,
                                   conversation=transcript() if conversation is None else conversation)

        def live_reading(*args, **kwargs):
            raise AssertionError("a saved seatChoices plan must need no live posture or ladders reading")
        monkeypatch.setattr(research.posture, "disabled", lambda: False)   # the live path is armed, and never used
        monkeypatch.setattr(research.posture, "read_bands", live_reading)
        monkeypatch.setattr(research.posture, "read_ladders", live_reading)

    def progress(self, **changes):
        self.events.append(copy.deepcopy(changes))
        latest = copy.deepcopy(self.run) if self.receipt is None else self.receipt
        latest.update(copy.deepcopy(changes))
        self.receipt = latest
        self.run.clear()
        self.run.update(copy.deepcopy(latest))
        self.receipts.append(copy.deepcopy(latest))

    def result(self):
        return asyncio.run(answering.answer(self.run, PROMPT, wf=self.wf, progress=self.progress))


# ----------------------------------------------------------------------------- the agent choice and the ladder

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


def test_the_target_follows_the_runs_own_size(tmp_path, monkeypatch):
    """The start's target comes from this run's ceiling (tool_numbers(size)), not a fixed number."""
    for size, expected in (("medium", 0.375), ("small", 0.24)):
        boom = BoomAnswer(tmp_path / size, monkeypatch, [Plan(answer="The answer.\n")],
                          run=run_record(tmp_path / size, tools=tool_numbers(size)))
        assert boom.result()["status"] == "ready"
        assert boom.seat.starts[0]["target"] == pytest.approx(expected)


def test_a_single_text_is_the_answer_as_it_is(tmp_path, monkeypatch):
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The whole answer. " + LONG)])
    result = boom.result()
    assert result["text"] == "The whole answer. " + LONG and result["answerer"]["messages"] == 1


def test_the_answerer_ladder_is_opus_alone_and_a_saved_plan_needs_no_live_reading(tmp_path, monkeypatch):
    """The default boom_answerers ladder is one rung; a run that saved its plan never reads posture or the ladders page,
    even with the live path armed (posture never disabled)."""
    events = []

    async def progress(**changes):
        events.append(changes)

    def live_reading(*args, **kwargs):
        raise AssertionError("a saved plan must need no live posture read")
    monkeypatch.setattr(research.posture, "disabled", lambda: False)
    monkeypatch.setattr(research.posture, "read_bands", live_reading)
    monkeypatch.setattr(research.posture, "read_ladders", live_reading)
    saved = run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh", "quick-opus55-max"]})
    asyncio.run(research.prepare_seats(saved, ["answerer"], progress=progress))
    assert saved["seatChoices"]["answerer"] == ["quick-opus55-xhigh", "quick-opus55-max"] and events == []

    # A fresh run reads once, and the page's own boom_answerers shape (Opus alone) is one rung: no fallback by default.
    monkeypatch.setattr(research.posture, "read_bands", lambda: ({}, None, None))
    monkeypatch.setattr(research.posture, "read_ladders", lambda: (
        {"boom_answerers": {"preferred": ["quick-opus55-xhigh"]}}, research.posture.LADDERS_PAGE))
    fresh = run_record(tmp_path)
    asyncio.run(research.prepare_seats(fresh, ["answerer"], progress=progress))
    assert fresh["seatChoices"]["answerer"] == ["quick-opus55-xhigh"]
    assert [sorted(event) for event in events[-1:]] == [["seatChoices", "seatPosture"]]
    assert events[-1]["seatPosture"]["ladders"] == research.posture.LADDERS_PAGE


def test_the_explicit_twin_is_rung_zero_and_the_ladder_supplies_the_single_fallback(tmp_path, monkeypatch, capsys):
    """--answer-agent (and its environment twin) is rung 0, kept even if it reads wall (a warning only); the ladder's next
    open rung is the one fallback. Every rung at its wall starts nothing (the named refusal helper_seat also makes)."""
    ladders = {"boom_answerers": {"preferred": ["quick-opus55-xhigh", "quick-opus55-max"]}}
    with pytest.raises(research.ResearchError, match="No open rung on the boom boom_answerers ladder"):
        research.seat_choices("answerer", None, reading=({"claude": "wall"}, ladders))
    monkeypatch.setenv(answering.ANSWER_AGENT_ENV, "quick-opus55-max")
    assert research.seat_choices("answerer", None, reading=({"claude": "wall"}, ladders)) == [
        "quick-opus55-max"]                             # the environment twin is rung 0, a wall a warning only
    assert "Explicit boom answerer quick-opus55-max reads wall; starting as asked." in capsys.readouterr().err
    # Rung 0 from the environment twin; the ladder's other open seat is the one fallback.
    assert research.seat_choices("answerer", None, reading=({}, ladders)) == ["quick-opus55-max", "quick-opus55-xhigh"]
    monkeypatch.delenv(answering.ANSWER_AGENT_ENV)
    assert research.seat_choices("answerer", None, reading=({}, ladders)) == ["quick-opus55-xhigh",
                                                                             "quick-opus55-max"]


def test_the_launch_facts_come_from_the_one_agent_file_reading():
    """answer_launch is the receipt's own pins: a Claude agent by its bare model id, an OpenCode one as provider/model,
    a host-only native alias by its backend."""
    assert answering.answer_launch("quick-opus55-max") == {
        "agent": "quick-opus55-max", "model": "claude-opus-5-5", "effort": "max", "backend": "claude"}
    assert answering.answer_launch("quick-sol61-high") == {
        "agent": "quick-sol61-high", "model": "openai/gpt-6.1-sol", "effort": "high", "backend": "opencode"}
    assert answering.answer_launch("quick-neon-xhigh") == {
        "agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon", "effort": "xhigh", "backend": "antigravity"}
    assert answering.answer_agent_choice("quick-neon-xhigh") == "quick-neon-xhigh"
    assert answering.answer_agent_choice("quick-neon-xhigh", no_chinese=True) == "quick-neon-xhigh"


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
    # The brief's parts (Appendix A), now naming the one file Dan reads and the unchecked file beside it.
    assert brief.startswith("You are a QUICK WORKER answering one question about one program for the boom, with "
                            "tools. Program: Gapless handoff ([ap:PROG]). Run boom-run-7. This is a question, not a "
                            "task: research, then write the answer file.")
    answer_path, unchecked_path = prepared["paths"]["answer"], prepared["paths"]["unchecked"]
    assert answer_path == str(tmp_path / "run" / "answer.md")
    assert unchecked_path == str(tmp_path / "run" / "unchecked.md")
    assert f"Answer file: {answer_path}\nUnchecked file: {unchecked_path}\n\n" in brief
    assert (f"Write the whole answer in UTF-8 to {answer_path}; only that file reaches Dan, not chat.") in brief
    assert (f"If important work remains unchecked, write it plainly in {unchecked_path}: that file marks the answer "
            "partial and is shown verbatim.") in brief
    assert "Otherwise leave the unchecked file absent. No chat marker is needed." in brief
    assert "## PARTIAL" not in brief and "in chat" not in brief.split("**What Dan reads.**")[1].split("Answer first")[0]
    assert "the program's whole deterministic packet (about " in brief and "rg -n" not in brief
    assert "under `## Gathered for this question`" in brief and "the newest Conductor messages in whole rounds" in brief
    assert "the earlier questions whose answers this one needs" not in brief   # no thread in this material
    assert answering.DAN_ON_ASKING in brief and "*semantic universe*" in brief and "It minimizes the tool calls." in brief
    from published_source import stable_entry
    launcher = str(stable_entry("scripts/oc.sh", origin=answering.__file__))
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


def test_a_second_seat_prepares_its_own_directory_and_files(tmp_path):
    """The fallback seat's own output directory: answerer-2/answer.md and answerer-2/unchecked.md, never seat one's."""
    prepared = answering.prepare_answer(run_record(tmp_path, answerScratch=str(tmp_path / "run" / "answerer-2")),
                                        PROMPT, clauses=clauses())
    assert prepared["paths"]["answer"] == str(tmp_path / "run" / "answerer-2" / "answer.md")
    assert prepared["paths"]["unchecked"] == str(tmp_path / "run" / "answerer-2" / "unchecked.md")
    assert Path(prepared["paths"]["brief"]).is_file() and Path(prepared["paths"]["attachment"]).is_file()
    assert prepared["paths"]["answer"] in prepared["brief"]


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


def test_a_delta_brief_asks_for_one_merged_answer_file(tmp_path):
    """E2's tested delta paragraphs keep their shape, with the file as the deliverable and the merge-never-append rule."""
    delta = {"baseRun": "boom-run-3", "baseAt": 1_700_000_000, "gatheredAt": 1_700_000_100,
             "changesPath": "/mnt/c/tmp/run/changes.md", "changesCharacters": 1200, "changesTokens": 400,
             "packetPath": "/mnt/c/tmp/run/packet.txt", "packetCharacters": 9000, "sameWords": False,
             "changed": True, "inline": True}
    brief = answering.prepare_answer(run_record(tmp_path, delta=delta), PROMPT, clauses=clauses())["brief"]
    assert "**as an update**" in brief and "then write the answer file." in brief
    assert (f"Answer file: {tmp_path / 'run' / 'answer.md'}") in brief
    assert "**Bring the answer up to date: merge, never append.**" in brief
    assert "## What changed since the earlier answer" in brief and "the earlier answer: run boom-run-3" in brief


def test_the_chained_ask_resumes_the_paused_agent_with_force_and_pauses_it_without(tmp_path):
    """Piece 13's D2 ([ap:H2DCKG]): after the pause and the ask the agent is idle by construction, and a steer to an
    idle worker is refused without --force, so the resume steer carries it; the pause reaches a running agent."""
    from published_source import stable_entry
    brief = answering.prepare_answer(run_record(tmp_path), PROMPT, clauses=clauses())["brief"]
    launcher = str(stable_entry("scripts/oc.sh", origin=answering.__file__))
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


# ----------------------------------------------------------------------------- usage and provenance, from the transcript

def test_usage_is_summed_and_tool_calls_and_asks_are_counted_from_the_transcript():
    turn = long_turn()
    turn.insert(1, reply("msg_A", "", at=1_010_400, tokens=(11, 1001, 201, 31)))   # the same response, its last usage
    assert answering.seat_usage([user("u-first", "…", 1_000_000), *turn]) == {
        "usage": {"input": 18, "cacheRead": 3501, "cacheWrite": 351, "output": 121},
        "modelCalls": 3, "peakInputTokens": 1352, "toolCalls": 3, "asks": 1}
    opencode = {**reply("msg_O", "x", at=1), "tokens": {"input": 3, "output": 4, "reasoning": 5,
                                                         "cache": {"read": 6, "write": 7}}}
    assert answering.seat_usage([opencode])["usage"] == {"input": 3, "cacheRead": 6, "cacheWrite": 7, "output": 9}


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
        "calls · 9K out · written after one nudge for a missing or unusable answer file · "
        "no Chinese model (the no-Chinese rule)")


def test_the_answerer_line_names_a_fallback_and_a_typed_incomplete_end():
    """The fallback names the seat before it and its recorded words; a typed attention or gone end is labelled incomplete
    by its category. DEFECT (reported, not pinned): the fallback clause interpolates the row's `end` dict as Python
    repr — "ended {'phase': …}" — where the gatherer's investigator_line renders its phase; the test asserts what the
    line must say, not the defect's shape, so a fix does not have to rewrite it."""
    answerer = {"agent": "quick-opus55-max", "model": "claude-opus-5-5", "effort": "max", "toolCalls": 1, "asks": 0,
                "seconds": 30, "usage": {"input": 10, "cacheRead": 20, "cacheWrite": 0, "output": 5},
                "fallback": True, "seats": [{"agent": "quick-opus55-xhigh",
                                             "end": {"phase": "attention", "category": "quota"},
                                             "reasons": ["a brand-new refusal sentence"]}],
                "end": {"phase": "attention", "category": "quota"}, "reasons": ["a brand-new refusal sentence"]}
    line = answering.answerer_line(answerer)
    assert "· after quick-opus55-xhigh ended " in line and "a brand-new refusal sentence" in line
    assert "· incomplete (quota): a brand-new refusal sentence" in line
    assert "· native usage unavailable: no host" in answering.answerer_line({**answerer, "usageUnavailable": "no host"})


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


# ----------------------------------------------------------------------------- one file-backed answer, end to end

def test_one_clean_seat_answers_from_its_file_and_leaves_the_owner_receipt(tmp_path, monkeypatch):
    answer = "# Unit 3\nThe proxy dropped frames, so it batches now.\n"
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer=answer)])
    result = boom.result()

    assert result["status"] == "ready" and result["error"] is None
    assert result["text"] == answer                      # the file, byte for byte; chat is never consulted
    assert (result["model"], result["effort"], result["account"], result["cached"]) == (
        "claude-opus-5-5", "xhigh", "personal", False)
    assert result["route"] == {"backend": "claude", "seat": SID, "launcher": "oc_view.answer"}
    assert result["seconds"] == 40.5 and isinstance(result["at"], float)
    assert set(summary.summary_result("unavailable")) <= set(result)
    usage = {"input": 17, "cacheRead": 3500, "cacheWrite": 350, "output": 120}
    assert result["usage"] == {**usage, "input_tokens": 17, "output_tokens": 120,
                               "cache_read_input_tokens": 3500, "cache_creation_input_tokens": 350}
    # The receipt's answerer facts: the model and its pins, the spend, the typed end, one seat, no fallback.
    facts = result["answerer"]
    assert {"agent", "model", "effort", "sessionId", "socket", "messages", "seconds", "completionTurn",
            "fallback", "requested", "end", "reasons", "noChinese", "usage", "modelCalls", "peakInputTokens",
            "toolCalls", "asks", "contextWindowTokens", "seats"} <= set(facts)
    assert (facts["agent"], facts["model"], facts["effort"], facts["backend"]) == (
        "quick-opus55-xhigh", "claude-opus-5-5", "xhigh", "claude")
    assert (facts["sessionId"], facts["socket"]) == (SID, "[ap:CAPT0]")
    assert facts["end"] == {"phase": "done", "category": None} and facts["reasons"] == []
    assert facts["completionTurn"] is False and facts["fallback"] is False
    assert facts["requested"] == "quick-opus55-xhigh" and facts["messages"] == 1
    assert facts["contextWindowTokens"] == 1_000_000     # the host's window for the pinned model
    assert (facts["usage"], facts["modelCalls"], facts["peakInputTokens"], facts["toolCalls"], facts["asks"]) == (
        usage, 3, 1352, 3, 1)
    assert [row["rung"] for row in facts["seats"]] == [0]

    # One start, on the ladder's only rung, pinned with the agent file's model and level, the material inline.
    [start] = boom.seat.starts
    assert {key: start[key] for key in ("agent", "socket", "program", "parent_seat", "lookup_conductor",
                                        "map_handles", "title", "launcher", "default_row", "model", "variant")} == {
        "agent": "quick-opus55-xhigh", "socket": "[ap:CAPT0]", "program": None, "parent_seat": None,
        "lookup_conductor": False, "map_handles": [], "title": "Boom answer · Gapless handoff",
        "launcher": "oc_view.answer", "default_row": "MGR_TOOL.boom",
        "model": "anthropic/claude-opus-5-5#xhigh", "variant": "xhigh"}
    assert start["target"] == pytest.approx(0.525)
    assert start["attachment"] == Path(tmp_path / "run" / "answer-first-message.md").read_text(encoding="utf-8")

    # Claimed before its start, with no session yet; the allocated identity is on the receipt before the file exists.
    claim = boom.seat.at_start[0]
    assert claim["session"] is None and isinstance(claim["startedAt"], float)
    assert claim["deliverable"] == str(tmp_path / "run" / "answer.md")
    assert boom.seat.persisted_session == [SID]
    assert boom.seat.waited == [(SID, 540)] and boom.seat.resumes == []

    # Workflowy: the three clauses read once, then the socket under the receipt Dock, holding the brief only.
    assert [call[2]["node_handle"] for call in boom.wf.calls if call[:2] == ("node", "read")] == list(answering.CLAUSES)
    assert all(call[2]["max_lines"] == 0 for call in boom.wf.calls if call[:2] == ("node", "read"))
    [(params, handle)] = boom.wf.captured
    assert (params["parent_handle"], handle) == ("[ap:MGRDOCK]", "[ap:CAPT0]")
    assert params["name"] == "🧰 Boom answer · Gapless handoff" and params["ap_id"] == "auto"
    assert params["record_kind"] == "socket"
    assert params["content"] == (tmp_path / "run" / "answer-brief.md").read_text(encoding="utf-8")

    # The run receipt the owner stores: one row, its files and typed end, and the answer's identities.
    row = boom.run["seats"]["answerer"][0]
    assert (row["rung"], row["agent"], row["session"], row["socket"], row["usable"]) == (
        0, "quick-opus55-xhigh", SID, "[ap:CAPT0]", True)
    assert row["deliverable"] == str(tmp_path / "run" / "answer.md")
    assert row["unchecked"] == str(tmp_path / "run" / "unchecked.md")
    assert row["end"] == {"phase": "done", "category": None} and row["nudged"] is False
    assert (boom.run["answerSessionId"], boom.run["answerSocket"]) == (SID, "[ap:CAPT0]")
    assert boom.run["answerPath"] == row["deliverable"] and boom.run["uncheckedPath"] == row["unchecked"]
    # The owner's own persistence: every save replaced run's contents; the stored receipt still holds the seat.
    stored = boom.receipts[-1]
    assert stored is not boom.run and stored["seats"]["answerer"][0]["session"] == SID
    assert stored["seats"]["answerer"][0]["end"] == {"phase": "done", "category": None}
    assert stored["answerSessionId"] == SID and stored["answerSocket"] == "[ap:CAPT0]"
    assert boom.events[0] == {"phase": "summarizing"}
    assert any(event["seats"]["answerer"][0].get("session") is None for event in boom.events if "seats" in event)
    assert "⚡ QUICK WORKER" in (tmp_path / "run" / "answerer.log").read_text(encoding="utf-8")


def test_the_chat_wording_machinery_is_deleted_from_the_adapter():
    """What the replacement removes: no exact `## PARTIAL` marker rule, no 600-character completion guard, no chat
    capture or terminal receipt, and no seat-cap retry loop. Asking for them by name must fail."""
    for gone in ("PARTIAL_INSTRUCTION", "COMPLETION", "CAPTURE_GUARD_CHARACTERS", "CAP_RETRY_SECONDS",
                 "CAP_RETRY_LIMIT", "_short", "_start_seat", "capture_texts", "own_input", "_settled", "_texts",
                 "_capture_socket", "_clock", "_sleep"):
        assert not hasattr(answering, gone), gone


def test_only_the_answer_file_decides_chat_wording_size_and_partial_markers_do_not(tmp_path, monkeypatch):
    """The deleted chat rules (the `## PARTIAL` first line, the 600-character completion turn) decide nothing: an exact
    marker and 6000 characters of chat beside a short answer file still publish the file, unlabelled."""
    chat = [user("u-first", "Your socket is [ap:CAPT0]: its note is your prompt.", 1_000_000),
            reply("msg_A", "## PARTIAL\nI am only part-way; the whole answer follows in chat.", at=1_000_100),
            reply("msg_B", "The complete answer, in chat: " + LONG * 8, at=1_040_000)]
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="Short file answer.")], conversation=chat)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "Short file answer."
    assert "partialReason" not in result["answerer"]
    assert len(boom.seat.starts) == 1 and boom.seat.resumes == []


def test_an_unchecked_file_marks_the_answer_partial_and_is_shown_verbatim(tmp_path, monkeypatch):
    unchecked = "I checked desktop, not phone; the phone path is untested.\n"
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n", unchecked=unchecked)])
    result = boom.result()
    assert result["status"] == "ready"
    assert result["text"] == ("Partial answer — Important work remains unchecked.\n\nThe answer.\n"
                              "\n\nUnchecked work (verbatim):\n" + unchecked)
    assert result["answerer"]["partialReason"] == "unchecked"   # the existing cache consumers keep their key
    assert boom.seat.resumes == [] and len(boom.seat.starts) == 1


def test_an_empty_unchecked_file_still_marks_the_answer_partial(tmp_path, monkeypatch):
    """Presence marks it, not content: an empty unchecked file is a partial answer and shows nothing more."""
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n", unchecked="")])
    result = boom.result()
    assert result["answerer"]["partialReason"] == "unchecked"
    assert result["text"] == ("Partial answer — Important work remains unchecked.\n\nThe answer.\n"
                              "\n\nUnchecked work (verbatim):\n")


def test_a_blank_answer_file_gets_one_nudge_on_the_same_seat_and_that_turn_is_used(tmp_path, monkeypatch):
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(answer="   \n", script=((0, "done"), (0, "done")),
             nudge=("The answer, written after the nudge.\n", None))])
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer, written after the nudge.\n"
    assert result["answerer"]["completionTurn"] is True
    assert "written after one nudge for a missing or unusable answer file" in answering.answerer_line(
        result["answerer"])
    assert len(boom.seat.starts) == 1 and boom.seat.waited == [(SID, 540), (SID, 540)]
    [nudge] = boom.seat.resumes
    assert (nudge["sid"], nudge["socket"], nudge["force"], nudge["timeout"]) == (SID, "[ap:CAPT1]", True, 540)
    # The nudge socket is a child of the seat's own socket, and its text names the file and the reason.
    params, handle = boom.wf.captured[1]
    assert (params["parent_handle"], handle) == ("[ap:CAPT0]", "[ap:CAPT1]")
    assert params["name"] == "🧰 Boom answer · finish the deliverable"
    assert params["ap_id"] == "auto" and params["record_kind"] == "socket"
    assert f"Your answerer deliverable at {tmp_path / 'run' / 'answer.md'} is missing or unusable" in params["content"]
    assert "The answer file is blank." in params["content"] and "Write it now." in params["content"]
    assert boom.run["answerCompletionSocket"] == "[ap:CAPT1]"
    row = boom.run["seats"]["answerer"][0]
    assert row["nudged"] is True and row["usable"] is True and row["end"] == {"phase": "done", "category": None}


def test_missing_answers_after_the_nudge_move_once_to_the_next_rung_with_its_own_socket_and_files(
        tmp_path, monkeypatch):
    """A second seat: a child socket of the first, its own answerer-2 directory, and only its own unchecked file shown."""
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(script=((0, "done"), (0, "done")), unchecked="Rung one's unchecked work.\n"),
        Plan(answer="The second seat's answer.\n", unchecked="Rung two's unchecked work.\n")], choices=choices)
    result = boom.result()
    assert result["status"] == "ready"
    assert result["text"].endswith("\n\nUnchecked work (verbatim):\nRung two's unchecked work.\n")
    assert "Rung one's unchecked work." not in result["text"]
    # One fallback, once: the first seat's clean failure after its nudge, never a third seat or a new nudge.
    assert [start["agent"] for start in boom.seat.starts] == list(choices)
    assert len(boom.seat.resumes) == 1
    rows = boom.run["seats"]["answerer"]
    assert [row["rung"] for row in rows] == [0, 1] and rows[0]["failed"] is True
    assert rows[0]["deliverable"] == str(tmp_path / "run" / "answer.md")
    assert rows[1]["deliverable"] == str(tmp_path / "run" / "answerer-2" / "answer.md")
    assert rows[1]["unchecked"] == str(tmp_path / "run" / "answerer-2" / "unchecked.md")
    # Sockets: seat one under the receipt Dock, its nudge under seat one, seat two also a child of seat one.
    assert [(params["parent_handle"], handle) for params, handle in boom.wf.captured] == [
        ("[ap:MGRDOCK]", "[ap:CAPT0]"), ("[ap:CAPT0]", "[ap:CAPT1]"), ("[ap:CAPT0]", "[ap:CAPT2]")]
    assert boom.seat.starts[1]["socket"] == "[ap:CAPT2]"
    facts = result["answerer"]
    assert facts["fallback"] is True and facts["requested"] == choices[0] and facts["agent"] == choices[1]
    assert [row["agent"] for row in facts["seats"]] == list(choices)
    line = answering.answerer_line(facts)
    assert "· after quick-opus55-xhigh ended" in line and "done" in line


def test_two_seats_are_the_cap_and_the_failure_names_each_end(tmp_path, monkeypatch):
    choices = ("quick-opus55-xhigh", "quick-opus55-max", "quick-opus55-high")
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(answer="  ", script=((0, "done"), (0, "done"))),
        Plan(answer="", script=((0, "done"), (0, "done")))], choices=choices)
    result = boom.result()
    assert result["status"] == "unavailable" and result["text"] is None
    assert result["error"].startswith("No new answer: Boom answerer has no usable deliverable and no next open rung.")
    assert result["error"].count("The answer file is blank.") == 2      # each seat's own recorded reason
    assert "quick-opus55-xhigh" in result["error"] and "quick-opus55-max" in result["error"]
    assert len(boom.seat.starts) == 2 and len(boom.seat.resumes) == 2
    assert [start["agent"] for start in boom.seat.starts] == list(choices[:2])   # three saved, two seats at most
    assert result["answerer"]["agent"] == "quick-opus55-max"


@pytest.mark.parametrize("phase,script,end,label", [
    ("attention", ((4, "attention"),), {"phase": "attention", "category": "quota"}, "quota"),
    ("gone", (("gone", "gone"),), {"phase": "gone", "category": None}, "gone")])
def test_attention_or_gone_with_a_usable_answer_is_partial_by_its_typed_category_and_its_words_are_diagnosis_only(
        tmp_path, monkeypatch, phase, script, end, label):
    """The table's second row: a usable file after a typed attention or gone end is used and labelled with the category
    (the phase where it has none); the provider's new refusal sentence is recorded and never steers anything (no
    fallback, no nudge)."""
    words = "personal-team-blocked:spending-limit: a newly worded provider refusal"
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    typed = {"error": {"category": "quota", "text": words}, "reasons": (words,)} if phase == "attention" else {}
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(answer="The answer, written before the wall.\n", script=script, **typed),
        Plan(answer="The fallback's answer.\n")], choices=choices)
    result = boom.result()
    assert result["status"] == "ready"
    assert result["text"] == (f"Partial answer — The answering turn ended {phase} "
                              f"({end['category'] or phase}).\n\n"
                              "The answer, written before the wall.\n")
    assert result["answerer"]["partialReason"] == (end["category"] or phase)
    assert result["answerer"]["end"] == end
    if phase == "attention":
        assert result["answerer"]["reasons"] == [words]          # diagnosis only, never a control input
    assert len(boom.seat.starts) == 1 and boom.seat.resumes == []    # usable work is never retried
    assert f"incomplete ({label})" in answering.answerer_line(result["answerer"])


@pytest.mark.parametrize("phase,script,end", [
    ("attention", ((4, "attention"),), {"phase": "attention", "category": "quota"}),
    ("gone", (("gone", "gone"),), {"phase": "gone", "category": None})])
def test_attention_or_gone_without_an_answer_moves_once_at_once_without_a_nudge(tmp_path, monkeypatch, phase, script,
                                                                               end):
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    capabilities = dict(error={"category": "quota", "text": "a freshly worded refusal"}) if phase == "attention" else {}
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(script=script, **capabilities), Plan(answer="The second seat's answer.\n")], choices=choices)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The second seat's answer.\n"
    assert len(boom.seat.starts) == 2 and boom.seat.resumes == []     # no nudge after a non-clean end
    assert boom.run["seats"]["answerer"][0]["end"] == end
    assert boom.run["seats"]["answerer"][0]["failed"] is True
    if phase == "gone":
        assert "the session no longer exists" in boom.run["seats"]["answerer"][0]["waitError"]


@pytest.mark.parametrize("code,phase", [(2, "running"), (5, "unknown")])
def test_a_running_or_unknown_seat_re_arms_and_never_starts_a_second_seat(tmp_path, monkeypatch, code, phase):
    """Exits 2 and 5 always re-arm: nothing is decided, and no second seat is started beside a live or unknown one."""
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n", script=((code, phase), (0, "done")))],
                      choices=choices)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer.\n"
    assert len(boom.seat.starts) == 1 and boom.seat.waited == [(SID, 540), (SID, 540)]
    assert boom.seat.resumes == []
    row = boom.run["seats"]["answerer"][0]
    assert row["observed"]["phase"] == "done" and bool(row.get("unknownSince")) is (code == 5)
    assert any(event["seats"]["answerer"][0].get("observed", {}).get("phase") == phase
               for event in boom.events if "seats" in event)


def waits_advance_the_clock(monkeypatch, boom, start=1_000_000.0):
    """Each native wait takes its whole window on a fake wall clock, as an unknown seat's 540 s waits did on 12-05/06."""
    clock = [start]
    wait = boom.seat.wait_any

    def timed_wait(sid, seconds):
        clock[0] += seconds
        return wait(sid, seconds)
    monkeypatch.setattr(answering.seat, "wait_any", timed_wait)
    monkeypatch.setattr(research.time, "time", lambda: clock[0])
    return clock


def unknown_waits(count):
    return ((5, "unknown"),) * count


BOUND_WAITS = research.UNKNOWN_BOUND_SECONDS // research.WAIT_SECONDS  # 20 windows of 540 s are the 3 h bound


def test_an_unknown_turn_end_ends_at_its_bound_and_a_written_answer_is_used_labelled_partial(tmp_path, monkeypatch):
    """The 12-05/06 hang: the seat wrote answer.md but its turn end read unknown for 26 h. Now the stretch ends at the
    bound (the first unknown reading starts it), as attention with its own category, and the file is the answer."""
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n", script=unknown_waits(BOUND_WAITS + 1))])
    waits_advance_the_clock(monkeypatch, boom)
    result = boom.result()
    assert result["status"] == "ready"
    assert result["text"] == ("Partial answer — The answering turn ended attention (turn end unknown).\n\n"
                              "The answer.\n")
    assert len(boom.seat.waited) == BOUND_WAITS + 1 and len(boom.seat.starts) == 1 and boom.seat.resumes == []
    row = boom.run["seats"]["answerer"][0]
    assert row["end"] == {"phase": "attention", "category": research.UNKNOWN_CATEGORY}
    assert row["error"] in row["reasons"] and "read unknown for 3.0 h without a break" in row["error"]
    assert result["answerer"]["partialReason"] == research.UNKNOWN_CATEGORY


def test_a_live_reading_breaks_the_unknown_stretch_so_a_working_seat_is_never_cut_off(tmp_path, monkeypatch):
    """Only an unbroken unknown stretch is bounded: two stretches just under the bound with a running reading between
    them re-arm throughout, and the turn's own done ends it unlabelled."""
    short = unknown_waits(BOUND_WAITS - 1)
    boom = BoomAnswer(tmp_path, monkeypatch,
                      [Plan(answer="The answer.\n", script=(*short, (2, "running"), *short, (0, "done")))])
    waits_advance_the_clock(monkeypatch, boom)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer.\n"
    assert len(boom.seat.waited) == 2 * (BOUND_WAITS - 1) + 2
    assert boom.run["seats"]["answerer"][0]["end"] == {"phase": "done", "category": None}


def test_an_unknown_seat_with_no_answer_at_its_bound_takes_the_ladder_or_fails_the_build(tmp_path, monkeypatch):
    """No usable file at the bound: no nudge (the end is not a clean done), the next rung starts once; with no rung
    left the answer fails, which the owner records as a failed attempt with the one-hour retry."""
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(script=unknown_waits(BOUND_WAITS + 1)),
                                              Plan(answer="The second seat's answer.\n")], choices=choices)
    waits_advance_the_clock(monkeypatch, boom)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The second seat's answer.\n"
    assert len(boom.seat.starts) == 2 and boom.seat.resumes == []
    first = boom.run["seats"]["answerer"][0]
    assert first["failed"] is True and first["end"]["category"] == research.UNKNOWN_CATEGORY

    alone = BoomAnswer(tmp_path / "alone", monkeypatch, [Plan(script=unknown_waits(BOUND_WAITS + 1))])
    waits_advance_the_clock(monkeypatch, alone)
    failed = alone.result()
    assert failed["status"] != "ready" and "no usable deliverable" in failed["error"]
    assert len(alone.seat.starts) == 1


def test_a_restarted_owner_keeps_the_recorded_unknown_stretch_and_ends_it_at_once_past_the_bound(tmp_path, monkeypatch):
    """unknownSince is on the seat's row, so an owner restarted (or a dead owner resumed by a look) four hours into an
    unknown stretch ends it on its first unknown reading instead of starting the count again."""
    start = 1_000_000.0
    run = run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh"]})
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(script=unknown_waits(1))], run=run)
    scratch = Path(run["scratch"])
    scratch.mkdir(parents=True)
    (scratch / "answer.md").write_text("Written before the owner stopped.\n", encoding="utf-8")
    run["seats"] = {"answerer": [{
        "rung": 0, **research.research_launch("quick-opus55-xhigh"), "session": SID, "socket": "[ap:CAPT0]",
        "startedAt": start - 5 * 3600, "end": None, "deliverable": str(scratch / "answer.md"),
        "unchecked": str(scratch / "unchecked.md"), "nudged": False, "reasons": [], "unknownSince": start - 4 * 3600}]}
    waits_advance_the_clock(monkeypatch, boom, start=start)
    result = boom.result()
    assert boom.seat.starts == [] and len(boom.seat.waited) == 1
    assert result["status"] == "ready" and result["text"].endswith("Written before the owner stopped.\n")
    assert run["seats"]["answerer"][0]["end"]["category"] == research.UNKNOWN_CATEGORY


def test_a_refused_start_with_no_session_is_that_rungs_failure_and_the_next_starts(tmp_path, monkeypatch):
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(start_error=SystemExit("❌ creating the quick session → 429: at capacity")),
        Plan(answer="The second rung's answer.\n")], choices=choices)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The second rung's answer.\n"
    first = boom.run["seats"]["answerer"][0]
    assert first["failed"] is True and first["end"] == {"phase": "gone", "category": "start failed"}
    assert first["deliverableError"] == "No session on its claimed socket."
    assert any("429" in reason for reason in first["reasons"])
    assert boom.seat.adopts == ["[ap:CAPT0]"]     # the claimed socket is reconciled before any fallback
    assert [start["agent"] for start in boom.seat.starts] == list(choices)


def test_a_seat_cap_refusal_is_not_retried_and_moves_once_to_the_next_rung(tmp_path, monkeypatch):
    """The old 30-second retry loop is gone: a cap refusal is one rung's typed start failure, then the next open rung."""
    cap = oc_backend.SeatError("⛔ the Claude seat cap is full (50 of 50)", oc_backend.EXIT_CAP)
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(start_error=cap), Plan(answer="The answer.\n")], choices=choices)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer.\n"
    assert len(boom.seat.starts) == 2          # exactly one attempt per rung
    first = boom.run["seats"]["answerer"][0]
    assert any("seat cap is full" in reason for reason in first["reasons"])


def test_a_refusal_with_no_next_rung_fails_the_build_at_once(tmp_path, monkeypatch):
    quota = oc_backend.SeatError("⛔ the Max quota is at 98% of the week: nothing started", oc_backend.EXIT_QUOTA)
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(start_error=quota)])
    result = boom.result()
    assert result["status"] == "unavailable" and result["text"] is None
    assert len(boom.seat.starts) == 1
    assert result["error"].startswith("No new answer: Boom answerer has no usable deliverable and no next open rung.")
    assert "the Max quota is at 98% of the week" in result["error"]
    assert result["answerer"]["agent"] == "quick-opus55-xhigh"


def test_a_nudge_the_seat_refuses_is_recorded_and_never_sent_twice(tmp_path, monkeypatch):
    choices = ("quick-opus55-xhigh", "quick-opus55-max")
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(script=((0, "done"), (0, "done")), nudge_code=3), Plan(answer="The second seat's answer.\n")],
        choices=choices)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The second seat's answer.\n"
    assert len(boom.seat.resumes) == 1                       # one nudge, never a retry loop
    assert "Nudge resume exit 3." in boom.run["seats"]["answerer"][0]["reasons"]


def test_a_chat_only_answer_never_publishes_and_fails_after_its_one_nudge(tmp_path, monkeypatch):
    """Only the file decides: a long, well-written chat answer with no answer.md is a missing deliverable. One nudge,
    then the role's failure; the chat words never reach Dan. DEFECT (reported, not worked around): a wholly absent
    answer file reads as the OS "No such file or directory", where `check` names only a blank file."""
    chat = [user("u-first", "Your socket is [ap:CAPT0]: its note is your prompt.", 1_000_000),
            reply("msg_A", "The complete answer, in chat: " + LONG * 8, at=1_040_000)]
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(script=((0, "done"), (0, "done")))], conversation=chat)
    result = boom.result()
    assert result["status"] == "unavailable" and result["text"] is None
    assert "answer.md" in result["error"] and "No such file or directory" in result["error"]
    assert len(boom.seat.resumes) == 1 and LONG not in str(result.get("error"))


def test_the_partial_label_reaches_the_existing_cache_consumers(tmp_path, monkeypatch):
    """`partialReason` stays on the account, so oc_view_cache.is_partial and summary_wire — the cache's own consumers —
    see a partial answer without reading the text prefix or any chat."""
    from oc_view_cache import is_partial
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n", unchecked="Phone untested.\n")])
    result = boom.result()
    assert is_partial(result) is True
    assert summary.summary_wire(result)["answerer"]["partialReason"] == "unchecked"
    whole = BoomAnswer(tmp_path / "whole", monkeypatch, [Plan(answer="The answer.\n")]).result()
    assert is_partial(whole) is False and "partialReason" not in summary.summary_wire(whole)["answerer"]


def test_a_stale_answer_file_from_an_earlier_run_is_removed_before_the_next_seat_starts(tmp_path, monkeypatch):
    """The run's scratch may hold an earlier attempt's answer.md: prepare removes it, so only this seat's file counts."""
    scratch = tmp_path / "run"
    scratch.mkdir(parents=True)
    (scratch / "answer.md").write_text("An earlier attempt's answer.\n", encoding="utf-8")
    (scratch / "unchecked.md").write_text("An earlier attempt's unchecked work.\n", encoding="utf-8")
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="This seat's answer.\n")])
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "This seat's answer.\n"
    assert "partialReason" not in result["answerer"] and "earlier attempt" not in result["text"]


def test_start_one_pins_the_agent_files_model_and_level_except_for_a_native_alias(tmp_path, monkeypatch):
    """start kwarg pins come from one place: a provider agent gets model and variant, a host-only native alias none;
    finder launches still refuse Neon through background_seat_policy."""
    calls = []
    monkeypatch.setattr(research.seat, "start_quick", lambda **kwargs: calls.append(kwargs) or "sid")
    log = str(tmp_path / "answerer.log")
    research._start_one({"agent": "quick-opus55-max", "model": "anthropic/claude-opus-5-5#max", "variant": "max"},
                        socket="[ap:S]", title="t", log_path=log, allocated=None)
    research._start_one({"agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon#xhigh", "variant": "xhigh"},
                        socket="[ap:S]", title="t", log_path=log, allocated=None,
                        launcher="oc_view.answer", default_row="MGR_TOOL.boom")
    assert (calls[0]["model"], calls[0]["variant"]) == ("anthropic/claude-opus-5-5#max", "max")
    assert "model" not in calls[1] and "variant" not in calls[1]
    assert len(calls) == 2
    with pytest.raises(research.ResearchError, match="Neon is forbidden"):
        research._start_one({"agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon#xhigh", "variant": "xhigh"},
                            socket="[ap:S]", title="t", log_path=log, allocated=None,
                            launcher="oc_view.find", default_row="MGR_TOOL.finder", kind="finder")
    assert len(calls) == 2


def test_a_recorded_answer_survives_an_unreadable_usage_source_and_names_its_gap(tmp_path, monkeypatch):
    """Usage is provenance, never a condition: a native transcript that cannot be read leaves the answer standing, with
    the reason named on the receipt and on the 🧰 line; an unknown account and window are tolerated too."""
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n")])

    def unreadable(*args, **kwargs):
        raise RuntimeError("the native usage source cannot be read")
    monkeypatch.setattr(answering, "read_conversation", unreadable)
    monkeypatch.setattr(answering, "seat_provenance", lambda *a: (None, None))
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer.\n"
    facts = result["answerer"]
    assert facts["usageUnavailable"] == "the native usage source cannot be read"
    assert facts["toolCalls"] is None and facts["modelCalls"] is None and facts["asks"] is None
    assert facts["contextWindowTokens"] is None and result["account"] is None
    assert result["usage"] == {"input": None, "cacheRead": None, "cacheWrite": None, "output": None,
                               "input_tokens": None, "output_tokens": None, "cache_read_input_tokens": None,
                               "cache_creation_input_tokens": None}
    line = answering.answerer_line(facts)
    assert "native usage unavailable: the native usage source cannot be read" in line
    assert not line.endswith("out")                      # no invented spend figures beside the gap


def test_the_allocated_callback_carries_the_session_socket_and_agent_before_delivery(tmp_path, monkeypatch):
    """start_quick's structured allocation callback is the receipt's identity source: keyword session, socket and agent,
    recorded before the seat writes anything, so a restart finds the same seat by its socket."""
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n")])
    assert boom.result()["status"] == "ready"
    assert boom.seat.allocated_kwargs == [{"session": SID, "socket": "[ap:CAPT0]", "agent": "quick-opus55-xhigh"}]
    # The claim was saved with no session; the allocated identity is saved before the file is read.
    claim_index = next(i for i, event in enumerate(boom.events)
                       if "seats" in event and event["seats"]["answerer"][0].get("startedAt")
                       and event["seats"]["answerer"][0].get("session") is None)
    identity_index = next(i for i, event in enumerate(boom.events)
                          if "seats" in event and event["seats"]["answerer"][0].get("session") == SID)
    usable_index = next(i for i, event in enumerate(boom.events)
                        if "seats" in event and event["seats"]["answerer"][0].get("usable"))
    assert claim_index < identity_index < usable_index


# ----------------------------------------------------------------------------- an owner restarted mid-answer

def test_a_restart_from_a_claimed_start_adopts_the_session_and_never_repeats_the_start(tmp_path, monkeypatch):
    """A claimed row with no session id yet: the restarted owner finds the seat on the socket and adopts it."""
    scratch = tmp_path / "run"
    scratch.mkdir(parents=True)
    (scratch / "answer.md").write_text("The answer the claimed seat wrote.\n", encoding="utf-8")
    row = {"rung": 0, "agent": "quick-opus55-xhigh", "model": "anthropic/claude-opus-5-5#xhigh", "variant": "xhigh",
           "session": None, "socket": "[ap:CLAIMED]", "startedAt": 1_700_000_000.0, "end": None,
           "deliverable": str(scratch / "answer.md"), "unchecked": str(scratch / "unchecked.md"),
           "nudged": False, "reasons": []}
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan()],
                      run=run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh"]},
                                     seats={"answerer": [row]}))
    boom.seat.adopt = SID
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer the claimed seat wrote.\n"
    assert boom.seat.starts == [] and boom.seat.adopts == ["[ap:CLAIMED]"]
    assert boom.run["seats"]["answerer"][0]["session"] == SID
    assert boom.run["answerSessionId"] == SID
    assert boom.wf.calls == []          # no clause read, no socket capture: that start is over


def test_a_restart_naming_the_legacy_seat_collects_it_and_never_starts_one(tmp_path, monkeypatch):
    """A receipt written before the seats list existed (answerSessionId and answerSocket only) is adopted the same way."""
    scratch = tmp_path / "run"
    scratch.mkdir(parents=True)
    (scratch / "answer.md").write_text("The answer from the seat's file.\n", encoding="utf-8")
    run = run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh"]},
                     answerSessionId=SID, answerSocket="[ap:OLD]",
                     answerPath=str(scratch / "answer.md"), uncheckedPath=str(scratch / "unchecked.md"))
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan()], run=run)
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer from the seat's file.\n"
    assert boom.seat.starts == [] and boom.seat.waited == [(SID, 540)]
    assert boom.run["seats"]["answerer"][0]["socket"] == "[ap:OLD]"
    assert boom.wf.calls == []


def test_a_restart_after_the_nudge_was_sent_collects_that_turn_and_never_sends_it_again(tmp_path, monkeypatch):
    """A row with nudged=True, its nudge socket recorded and no end: the restarted owner waits on the same seat."""
    scratch = tmp_path / "run"
    scratch.mkdir(parents=True)
    (scratch / "answer.md").write_text("The answer from the nudge turn.\n", encoding="utf-8")
    row = {"rung": 0, "agent": "quick-opus55-xhigh", "model": "anthropic/claude-opus-5-5#xhigh", "variant": "xhigh",
           "session": SID, "socket": "[ap:CAPT0]", "startedAt": 1_700_000_000.0, "end": None,
           "deliverable": str(scratch / "answer.md"), "unchecked": str(scratch / "unchecked.md"),
           "nudged": True, "nudgeSocket": "[ap:CAPT1]", "reasons": []}
    # This row's turn was already sent (nudged), so no start and no resume: the restarted owner only waits on it.
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="unused")],
                      run=run_record(tmp_path, seats={"answerer": [row]}))
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer from the nudge turn.\n"
    assert boom.seat.starts == [] and boom.seat.resumes == []      # that turn is already sent; collect it only
    assert boom.seat.waited == [(SID, 540)]
    assert result["answerer"]["completionTurn"] is True
    assert boom.run["seats"]["answerer"][0]["nudged"] is True


def test_a_start_that_allocated_a_session_then_failed_is_adopted_not_repeated(tmp_path, monkeypatch):
    """A start cut off after its session exists is that session's to finish: the socket is reconciled and the same seat
    is collected, never started again, and the recorded start error stays diagnosis on the row."""
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer from the allocated seat.\n")],
                      choices=("quick-opus55-xhigh", "quick-opus55-max"))
    original = boom.seat.start_quick

    def allocated_then_failed(**kwargs):
        original(**kwargs)          # allocates the identity, writes the file, then the send is lost
        raise SystemExit("the first message's reply was lost")
    monkeypatch.setattr(answering.seat, "start_quick", allocated_then_failed)
    boom.seat.adopt = SID
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer from the allocated seat.\n"
    assert len(boom.seat.starts) == 1 and boom.seat.adopts == []        # allocated was recorded; no reconcile needed
    row = boom.run["seats"]["answerer"][0]
    assert row["session"] == SID and any("reply was lost" in reason for reason in row["reasons"])
    assert len(boom.run["seats"]["answerer"]) == 1                      # no fallback beside a live session


def test_a_claimed_start_with_no_session_on_its_socket_fails_that_rung_and_moves_once(tmp_path, monkeypatch):
    """A claimed row with startedAt but no session id (the start's own fate unknown) is reconciled first: no session
    on its socket proves that rung failed, and one fallback starts. No start is repeated on the claimed socket."""
    scratch = tmp_path / "run"
    scratch.mkdir(parents=True)
    row = {"rung": 0, "agent": "quick-opus55-xhigh", "model": "anthropic/claude-opus-5-5#xhigh", "variant": "xhigh",
           "session": None, "socket": "[ap:CLAIMED]", "startedAt": 1_700_000_000.0, "end": None,
           "deliverable": str(scratch / "answer.md"), "unchecked": str(scratch / "unchecked.md"),
           "nudged": False, "reasons": []}
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="unused"),
                                              Plan(answer="The fallback seat's answer.\n")],
                      run=run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh", "quick-opus55-max"]},
                                     seats={"answerer": [row]}))
    boom.seat.adopt = None                       # proved absence on the claimed socket
    result = boom.result()
    assert result["status"] == "ready", result.get("error")
    assert result["text"] == "The fallback seat's answer.\n"
    assert boom.seat.adopts == ["[ap:CLAIMED]"]
    first, second = boom.run["seats"]["answerer"]
    assert first["failed"] is True and first["end"] == {"phase": "gone", "category": "start failed"}
    assert first["deliverableError"] == "No session on its claimed socket."
    assert second["rung"] == 1 and second["socket"] == "[ap:CAPT0]"   # the fake's first capture, a fresh socket
    assert [start["agent"] for start in boom.seat.starts] == ["quick-opus55-max"]   # never the claimed rung again


# ----------------------------------------------------------------------------- the no-Chinese rule at the start

def test_a_company_facing_run_briefs_no_web_lookups_and_answers_on_its_allow_listed_rung(tmp_path, monkeypatch):
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n")],
                      run=run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh"]}, noChinese=True))
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer.\n"
    assert "No web lookups: this program is company-facing." in boom.seat.starts[0]["attachment"]
    assert result["answerer"]["noChinese"] is True


def test_a_saved_chinese_rung_is_refused_before_any_start_under_the_no_chinese_rule(tmp_path, monkeypatch):
    """The start-time allow-list refusal is the one refusal, and it protects a named property: nothing starts."""
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n")],
                      run=run_record(tmp_path, seatChoices={"answerer": ["quick-ds41go-flash"]}, noChinese=True))
    result = boom.result()
    assert result["status"] == "unavailable" and result["text"] is None
    assert "is not allowed under the no-Chinese rule; not started." in result["error"]
    assert boom.seat.starts == []


def test_answerer_start_opts_out_of_socket_result_instructions(tmp_path, monkeypatch):
    """prepare_answer forbids writing ## Result in Workflowy; answer() tells start_quick socket_result=False."""
    boom = BoomAnswer(tmp_path, monkeypatch, [Plan(answer="The answer.\n")],
                      run=run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh"]}, noChinese=True))
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "The answer.\n"
    assert boom.seat.starts[0]["socket_result"] is False
    assert "**Never** write in Workflowy (no `## Result`" in boom.seat.starts[0]["attachment"]


def test_neon_agent_window_uses_native_planning_reference():
    window = answering.agent_window("quick-neon-xhigh")
    assert window == 498_303
    assert answering.seat_target(window, tool_numbers("medium")["ceiling"]) == pytest.approx(375_000 / 498_303)
    assert answering.seat_target(window, tool_numbers("large")["ceiling"]) == 1.0


def test_antigravity_conversation_and_provenance_never_hit_opencode(monkeypatch):
    monkeypatch.setattr(answering.common, "oc_messages", lambda sid: pytest.fail("agy- must not hit OpenCode messages"))
    monkeypatch.setattr(answering.common, "oc_session", lambda sid: pytest.fail("agy- must not hit OpenCode session"))
    # Offline host raises honest AnswerError("unavailable: <reason>")
    with pytest.raises(answering.AnswerError, match=r"^unavailable: "):
        answering.read_conversation("agy-11111111-1111-4111-8111-111111111111")
    # Live host routes through oc_claude_view.agy_messages (include_tool_bodies=False)
    import oc_claude_view as cv
    expected = [{"id": "u1", "type": "assistant", "time": {"created": 1000},
                 "content": [{"type": "text", "text": "Neon answer"}]}]
    seen_kw = {}
    def fake_agy_messages(sid, **kw):
        seen_kw.update(kw)
        return expected
    monkeypatch.setattr(cv, "agy_messages", fake_agy_messages)
    assert answering.read_conversation("agy-11111111-1111-4111-8111-111111111111") == expected
    assert seen_kw.get("include_tool_bodies") is False
    import oc_agy
    monkeypatch.setattr(oc_agy, "connect", lambda wait=False: object())
    monkeypatch.setattr(oc_agy, "state", lambda host, sid: {"context": {"reported_window": 1_048_576}})
    assert answering.seat_provenance("agy-11111111-1111-4111-8111-111111111111", "antigravity/gemini-4-neon") == (
        None, 1_048_576)


def test_answerer_line_labels_backend_from_typed_fact_and_formats_agy_unavailable():
    neon = {"agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon", "effort": "xhigh",
            "backend": "antigravity", "seconds": 95, "usageUnavailable": "unavailable"}
    assert answering.answerer_line(neon) == (
        "🧰 Answer · antigravity/gemini-4-neon:xhigh (quick-neon-xhigh) on Antigravity · 2 min · "
        "native usage unavailable")
    # Typed backend fact wins over model prefix.
    typed_claude = {"agent": "custom", "model": "custom/model", "effort": "xhigh", "backend": "claude",
                    "toolCalls": 0, "asks": 0, "seconds": 30,
                    "usage": {"input": 0, "cacheRead": 0, "cacheWrite": 0, "output": 0}}
    assert " on Max · " in answering.answerer_line(typed_claude)
    typed_oc = {**typed_claude, "model": "claude-named-on-opencode", "backend": "opencode"}
    assert " on OpenCode · " in answering.answerer_line(typed_oc)


def test_pre_recorded_quota_refusal_row_steps_answerer_to_neon_rung_with_provenance(tmp_path, monkeypatch):
    real_read = answering.read_conversation
    refused = {"rung": 0, "agent": "quick-opus55-xhigh", "model": "anthropic/claude-opus-5-5#xhigh", "variant": "xhigh",
               "session": None, "socket": None, "startedAt": None,
               "end": {"phase": "attention", "category": "quota"}, "deliverable": None, "nudged": False,
               "failed": True, "deliverableError": "the Max quota is exhausted",
               "reasons": ["the Max quota is exhausted"]}
    run = run_record(tmp_path, seatChoices={"answerer": ["quick-opus55-xhigh", "quick-neon-xhigh"]},
                     seats={"answerer": [refused]})
    boom = BoomAnswer(tmp_path, monkeypatch, [
        Plan(), Plan(answer="Answered by Neon.\n", sid="agy-22222222-2222-4222-8222-222222222222")], run=run)
    monkeypatch.setattr(answering, "read_conversation", real_read)
    import oc_agy
    monkeypatch.setattr(oc_agy, "connect", lambda wait=False: object())
    monkeypatch.setattr(oc_agy, "state", lambda host, sid: {"context": {"reported_window": 1_048_576}})
    result = boom.result()
    assert result["status"] == "ready" and result["text"] == "Answered by Neon.\n"
    assert [s["agent"] for s in boom.seat.starts] == ["quick-neon-xhigh"]
    line = answering.answerer_line(result["answerer"])
    assert "antigravity/gemini-4-neon:xhigh (quick-neon-xhigh) on Antigravity" in line
    assert "after quick-opus55-xhigh ended attention (quota): the Max quota is exhausted" in line


def test_the_crunch_file_puts_its_seat_ahead_of_the_builtin_default_and_changes_nothing_else(monkeypatch, capsys):
    """config/claude-crunch.json's boom_answerers (Dan's Claude-less days): its first seat answers when neither the
    flag nor the environment names an agent. An explicit agent and the environment still win, and the no-Chinese rule
    keeps an allow-listed crunch seat."""
    import claude_crunch
    monkeypatch.delenv(answering.ANSWER_AGENT_ENV, raising=False)
    monkeypatch.setattr(claude_crunch, "_read",
                        lambda: {"seat_ladders": {"boom_answerers": {"preferred": ["sol61-xhigh"]}}})
    assert answering.answer_agent_choice(None) == "quick-sol61-xhigh"
    assert capsys.readouterr().err == ""
    assert answering.answer_agent_choice("quick-no-such-agent") == "quick-sol61-xhigh"
    assert "'quick-no-such-agent' is not a registered quick agent; using quick-sol61-xhigh" in capsys.readouterr().err
    assert answering.answer_agent_choice("quick-sol61-high") == "quick-sol61-high"   # the flag still wins
    monkeypatch.setenv(answering.ANSWER_AGENT_ENV, "quick-opus55-max")
    assert answering.answer_agent_choice(None) == "quick-opus55-max"                 # so does the environment
    monkeypatch.delenv(answering.ANSWER_AGENT_ENV)
    assert answering.answer_agent_choice("quick-glm53sub-max", no_chinese=True) == "quick-sol61-xhigh"
    assert "not allowed under the no-Chinese rule; using quick-sol61-xhigh" in capsys.readouterr().err
