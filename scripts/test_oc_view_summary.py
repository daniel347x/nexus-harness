"""Story prompt, single sealed writer and additive projections; cache/cadence live in their own owner tests."""
import hashlib
import json
from types import SimpleNamespace

import pytest

import oc_view_summary as S


def evidence():
    return {"handle": "[ap:PROGRM]", "title": "Gapless handoff", "orientation": "SkyView and current Brief.",
            "history": "Report -001 whole, including its dated continuation.\nDecision: unit 2, the gapless proxy handoff.",
            "overlays": "Whole Ledger\nCuration: old halt resolved; CF-1 settled.\nCurrent plan and state.",
            "coverage": {"status": "partial", "missing": ["[ap:MISSNG]"], "omissions": []}}


def test_prompt_perspective_precedence_and_relevance_scaled_formatting():
    system = S.SYSTEM + S.FOCUS_SYSTEM
    for text in ("FOR", "THE STORY SO FAR", "STATUS", "Newer evidence takes precedence", "Curation/dispositions",
                 "implemented", "accepted", "activated", "brief earlier trajectory", "Neither paragraphs nor bullets"):
        assert text in system
    assert "under 250 words" not in system and "three to seven" not in system


def test_prompt_opens_with_the_bottom_line_and_its_habits_fit_any_program():
    system = " ".join(S.SYSTEM.split())
    assert system.index("Open with two or three plain sentences") < system.index("FOR, THE STORY SO FAR, STATUS")
    for text in ("what Dan or the Manager must decide, or that nothing needs him", "tell the few consequential developments as situations",
                 "missing authority or approval, an unchecked claim", "a measured result with what it was compared against",
                 "use their framing, never their claims as proof", "are the work itself, not commentary",
                 "A program with no such place gets no such line.",
                 "for a document or message: drafted, checked, reviewed, approved, sent"):
        assert text in system
    assert S.FOCUS_SYSTEM.strip().startswith("The final JSON string is Dan's question") and "Answer it directly" in S.FOCUS_SYSTEM


def test_prompt_stable_orientation_history_then_overlays_current_now_and_exact_hint():
    hint = 'Past day only.\u2028Now: explain "what remains". 📇'
    card = {"purpose": {"text": "Why it exists.", "at": 1}, "result": {"text": "Old HALT", "at": 2}}
    prompt = S.build_prompt(evidence(), card=card, current={"text": "The current Conductor resolved it."}, hint=hint, now=123)
    # The card heads the frame whole (its Result a dated snapshot), as the packet's orientation carries it.
    offsets = [prompt.index(x) for x in ("Why it exists.", "### Card Result/Owed (dated snapshot)", "Old HALT",
                                        "SkyView and current Brief", "Report -001", "Whole Ledger",
                                        "The current Conductor resolved it.", "Now: 123", "## Dan's summary focus")]
    assert offsets == sorted(offsets)
    focus = prompt.split("## Dan's summary focus (JSON string)\n", 1)[1]
    assert json.loads(focus) == hint and len(focus.splitlines()) == 1


def test_no_whole_prompt_head_crop_and_hint_independent_evidence():
    bundle = evidence()
    bundle["history"] = "Beginning of journey\n" + "x" * 350000 + "\nHistorical end"
    ordinary = S.build_prompt(bundle, current="Current tip", now=1)
    focused = S.build_prompt(bundle, current="Current tip", now=1, hint="A question")
    assert focused.split("\n\n## Dan's summary focus", 1)[0] == ordinary
    assert "Beginning of journey" in ordinary and "Historical end" in ordinary and "Current tip" in ordinary
    assert "[cut at" not in ordinary


def test_delta_receives_base_not_live_appendix_and_merges_brand_new_account():
    prompt = S.build_prompt(evidence(), prior={"text": "The prior model base"}, current="Current messages", now=1)
    assert "brand new account" in prompt and "do not merely append" in prompt
    assert prompt.index("The prior model base") < prompt.index("Report -001") < prompt.index("Current messages")


def test_sealed_writer_one_call_real_provenance_and_no_prompt_hash_cache(monkeypatch):
    calls = []
    def write(system, prompt, model, effort):
        calls.append((system, prompt, model, effort))
        return {"text": "FOR: Purpose.\n\nTHE STORY SO FAR: Built.\n\nSTATUS: Reviewing.", "model": "actual-writer",
                "effort": "high", "account": "fixture", "seconds": 3.2, "usage": {"input_tokens": 10}}
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    monkeypatch.setattr(S.time, "time", lambda: 123)
    answer = S.summarize_one("Actual selected sources", "claude-opus-5-5", "medium")
    assert calls == [(S.SYSTEM, "Actual selected sources", "claude-opus-5-5", "medium")]
    assert answer["at"] == 123 and answer["model"] == "actual-writer" and answer["effort"] == "high"
    assert answer["account"] == "fixture" and not answer["cached"]


def test_the_sealed_writer_writes_the_standing_account_only(monkeypatch):
    """[ap:UZA2ED] §4: summarize_one has no question branch (SYSTEM alone, no hint); FOCUS_SYSTEM lives on only in
    tool mode's answering brief (oc_view_answer.prepare_answer)."""
    import inspect
    systems = []
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda system, *a, **k: systems.append(system)
                                                                or {"text": "FOR: ok"}))
    S.summarize_one("Evidence", "claude-opus-5-5", "high")
    assert systems == [S.SYSTEM] and "hint" not in inspect.signature(S.summarize_one).parameters
    with pytest.raises(TypeError):
        S.summarize_one("Evidence", "claude-opus-5-5", "high", hint="What remains?")
    assert S.FOCUS_SYSTEM.strip().startswith("The final JSON string is Dan's question or focus.")


@pytest.mark.parametrize("effort", ["medium", "high", "xhigh", "max", None])
def test_writer_time_limit_grows_with_level(monkeypatch, effort):
    """D2 removed wall-clock writer deadlines: summarize_one passes exact (system, prompt, model, effort) with no limit."""
    calls = []
    def write(system, prompt, model, effort_arg):
        calls.append((model, effort_arg))
        return {"text": "FOR: P.\n\nTHE STORY SO FAR: B.\n\nSTATUS: R.", "model": "w", "effort": effort_arg}
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    assert not hasattr(S, "CALL_SECONDS") and not hasattr(S, "call_limit")
    S.summarize_one("Small evidence", "claude-opus-5-5", effort)
    assert calls == [("claude-opus-5-5", effort)]


@pytest.mark.parametrize("reply", ["", "   ", None])
def test_empty_answer_is_not_ready(monkeypatch, reply):
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda *a, **k: {"text": reply}))
    result = S.summarize_one("Evidence", "claude-opus-5-5", "high")
    assert result["status"] == "unavailable" and result["at"] is None and result["text"] is None


def test_the_writer_s_time_limit_grows_with_a_large_prompt_so_size_never_stops_it(monkeypatch):
    """Large prompts pass through whole to the writer with zero deadline or size truncation."""
    sizes = []
    def write(system, prompt, model, effort):
        sizes.append(len(prompt))
        return {"text": "FOR: ok"}
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    for size in (1_000, 440_000, 1_154_000, 1_540_000):  # about 455, 200K, 525K and 700K estimated tokens
        assert S.summarize_one("x" * size, "claude-opus-5-5", "high")["status"] == "ready"
    assert sizes == [1_000, 440_000, 1_154_000, 1_540_000]


def test_writer_failure_is_explicit_not_a_core_failure(monkeypatch):
    class FakeWriterError(Exception):
        def __init__(self, msg):
            super().__init__(msg)
            self.detail_code = "writer_unavailable"

    def fail_typed(*a, **k):
        raise FakeWriterError("Fixture transport unavailable")

    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=fail_typed, WriterError=FakeWriterError))
    res = S.summarize_one("Evidence", "claude-opus-5-5", "high")
    assert res["status"] == "unavailable" and res["error"] == "Fixture transport unavailable"
    assert res["error_code"] == "writer_unavailable"

    def fail_unexpected(*a, **k):
        raise RuntimeError("Unexpected bug")

    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=fail_unexpected, WriterError=FakeWriterError))
    with pytest.raises(RuntimeError, match="Unexpected bug"):
        S.summarize_one("Evidence", "claude-opus-5-5", "high")


def test_wire_additions_keep_original_types_and_actual_fallback_clocks():
    result = {"status": "ready", "text": "Earlier base\n\nLive messages", "at": 100, "cached": True,
              "model": "original-writer", "effort": "medium", "seconds": 2, "usage": {}, "error": None,
              "mode": "summary", "cache": {"displayed": {"mode": "summary", "hint": None}, "focusMatched": False,
                 "watermark": {"conductor": 2, "report": "[ap:REPORT]", "modifiedAt": 90}, "lastFullAt": 100, "gatheringAt": 80},
              "live": {"asOf": 200, "since": 140, "text": "Live messages", "messages": [{"at": 199, "text": "Newest"}]},
              "update": {"runId": "a" * 32, "mode": "summary", "state": "summarizing", "kind": "delta", "startedAt": 190,
                         "markers": ["[ap:WAITAP]"], "nextAutomaticAt": None}, "_json": True}
    wire = S.summary_wire(result)
    assert wire["at"] == 100000 and wire["model"] == "original-writer" and wire["effort"] == "medium"
    assert wire["live"]["messages"][0]["at"] == 199000 and wire["cache"]["watermark"]["modifiedAt"] == 90000
    assert wire["update"]["result"] is None and wire["update"]["doorbell"] is None
    assert wire["status"] in {"ready", "disabled", "skipped", "unavailable"}


def test_text_keeps_blank_lines_and_does_not_repeat_live_appendix():
    result = {"status": "ready", "text": "FOR: Why.\n\nTHE STORY SO FAR: Journey.\n\nSTATUS: Tip.\n\nLive words",
              "at": 100, "cached": True, "model": "claude-opus-5-5", "effort": "high", "usage": {},
              "live": {"text": "Live words"}}
    lines = S.summary_lines(result)
    assert "   " in lines and "\n".join(lines).count("Live words") == 1
    assert "context unchanged" not in lines[0]


def test_model_choice(monkeypatch):
    monkeypatch.delenv("OC_VIEW_SUMMARY_MODEL", raising=False)
    assert S.model_choice() == ("claude-opus-5-5", "high")
    assert S.model_choice("claude-sonnet-5-5:high") == ("claude-sonnet-5-5", "high")
    assert S.model_choice("claude-opus-5-5") == ("claude-opus-5-5", "medium")
    # D2 removed the OC_VIEW_SUMMARY_MODEL env override side channel.
    monkeypatch.setenv("OC_VIEW_SUMMARY_MODEL", "claude-haiku-5-5")
    assert S.model_choice() == ("claude-opus-5-5", "high")


def test_pane_writer_is_imported_read_only():
    writer = S._writer()
    assert callable(writer.write) and writer.parse_choice("claude-opus-5-5") == ("claude-opus-5-5", "high")


def stored(hint, at, text):
    return {"hint": hint, "account": {"status": "ready", "text": text, "at": at}}


def test_thread_block_attaches_verbatim_oldest_first_and_never_caps():
    big = lambda tag: f"{tag} " + "z" * 50_000  # about 23K estimated tokens each, about 68K in all
    entries = {"k1": stored("First?", 1.8e9, big("ONE")), "k2": stored("Second?", 1.8e9 + 60, big("TWO")),
               "k3": stored("Third?", 1.8e9 + 120, big("THREE"))}
    block = S.thread_block(entries, ["k1", "k2", "k3"])
    assert [row["key"] for row in block["attached"]] == ["k1", "k2", "k3"] and block["dropped"] == []
    assert block["related"] == ["k1", "k2", "k3"] and block["tokens"] > 60_000  # the old 60K cap is gone
    text = block["text"]
    assert text.startswith(S.THREAD_HEAD) and all(big(tag) in text for tag in ("ONE", "TWO", "THREE"))
    assert text.index('"First?"') < text.index("Earlier question 2") < text.index('"Second?"') < text.index('"Third?"')
    # A question no longer stored is recorded, not invented.
    alone = S.thread_block({"k3": entries["k3"]}, ["gone", "k3"])
    assert [row["key"] for row in alone["attached"]] == ["k3"] and alone["missing"] == ["gone"] and not alone["dropped"]
    assert S.thread_block({}, ["gone"]) == {"text": "", "related": ["gone"], "tokens": 0, "missing": ["gone"],
                                            "dropped": [], "attached": []}


def test_prompt_places_the_thread_just_before_the_question_and_without_it_is_unchanged():
    plain = S.build_prompt(evidence(), current="Tip", now=1, hint="And why?")
    assert S.build_prompt(evidence(), current="Tip", now=1, hint="And why?", thread=None) == plain
    threaded = S.build_prompt(evidence(), current="Tip", now=1, hint="And why?", thread="## Earlier questions in this thread\nQ")
    assert threaded.index("Now: 1") < threaded.index("## Earlier questions") < threaded.index("## Dan's summary focus")
    assert threaded.replace("## Earlier questions in this thread\nQ\n\n", "") == plain
    assert "Earlier questions" not in S.build_prompt(evidence(), now=1, thread="## Earlier questions in this thread")


def test_combine_questions_sends_whole_answers_in_order_and_selects_by_number():
    rows = [{"key": "k1", "hint": "What happened in leg 2?", "at": 1.8e9, "entry": stored("x", 0, "A" * 2000)},
            {"key": "k2", "hint": "Why did it fail?", "at": 1.8e9 + 60,
             "entry": {**stored("y", 0, "B" * 100), "thread": {"related": ["k1"]}}}]
    seen = {}
    def write(system, prompt, model, effort):
        seen.update(system=system, prompt=prompt, model=model, effort=effort)
        return {"text": 'Selected.\n{"related": [2, 1, 9, true, "1"]}'}
    assert S.combine_questions("Following up on that, who fixed it?", rows, "claude-opus-5-5", title="Unit 4",
                               write=write) == {"base": None, "related": ["k1", "k2"]}  # the older reply, oldest first
    prompt = seen["prompt"]
    # Its default level is xhigh (TOOL_COMBINER_MODEL's), with zero wall-clock deadline.
    assert (seen["model"], seen["effort"]) == ("claude-opus-5-5", "xhigh")
    assert "never answer, rewrite or summarize" in seen["system"] and S.COMBINER_RULES in prompt
    assert "\nAnswer:\n" + "A" * 2000 + "\n\n" in prompt and "Answer begins" not in prompt and "B" * 100 in prompt
    assert prompt.index('"What happened in leg 2?"') < prompt.index('"Why did it fail?"') < prompt.index("### New question")
    assert "Earlier question 2 · answered 2027-01-15" in prompt and " · it was answered with 1 attached\n" in prompt
    assert prompt.rstrip().endswith(json.dumps("Following up on that, who fixed it?"))
    assert S.combine_questions("New", rows, "m", write=lambda *a, **k: {"text": '{"related": []}'}) == \
        {"base": None, "related": []}
    with pytest.raises(ValueError):
        S.combine_questions("New", rows, "m", write=lambda *a, **k: {"text": "Probably the second one."})


@pytest.mark.parametrize("reply, chosen", [
    ('{"base": 1, "related": []}', {"base": "k1", "related": []}),  # E3: half the attaching calls named only a base
    ('{"base": 2}', {"base": "k2", "related": []}),
    ('{"base": null, "related": [2]}', {"base": None, "related": ["k2"]}),
    ('{"base": 2, "related": [3, 1]}', {"base": "k2", "related": ["k1", "k3"]}),  # both, related oldest first
    ('{"base": 2, "related": [2, 1, 2]}', {"base": "k2", "related": ["k1"]}),  # a base also listed counts once
    ('{"related": [3, 1]}', {"base": None, "related": ["k1", "k3"]}),  # the older reply: no base
    ('{"base": 9, "related": [0, 4, true, "1", 1.0, [2], 3]}', {"base": None, "related": ["k3"]}),  # outside: ignored
    ('{"base": true, "related": []}', {"base": None, "related": []}),
    ('{"base": null, "related": []}', {"base": None, "related": []}),
])
def test_the_selector_reads_both_base_and_related(reply, chosen):
    """[ap:NO3P6I] §1.7: the reply is {"base": N | null, "related": [N, …]}; numbers outside the candidates are
    ignored, a base also listed in related counts once, and the older {"related": […]} shape still parses."""
    rows = [{"key": f"k{n}", "hint": f"Question {n}?", "at": 1.8e9 + n, "entry": stored("x", 0, f"Answer {n}.")}
            for n in (1, 2, 3)]
    assert S.combine_questions("New?", rows, "m", write=lambda *a, **k: {"text": reply}) == chosen


@pytest.mark.parametrize("reply", ["Probably the second one.", '{"base": null}', '{"base": 9}', '{"base": "1"}',
                                   '{"related": 2}', '{"base": null, "related": "1"}', "[1]", '{"base": 1', ""])
def test_a_reply_with_neither_a_usable_base_nor_a_related_list_raises(reply):
    rows = [{"key": "k1", "hint": "Question?", "at": 1.8e9, "entry": stored("x", 0, "Answer.")}]
    with pytest.raises(ValueError, match="neither a base nor a related list"):
        S.combine_questions("New?", rows, "m", write=lambda *a, **k: {"text": reply})


def test_the_selector_s_rules_are_part_c_with_fix_b_and_the_reply_e3_tested():
    """[ap:NO3P6I] §1.7: [ap:ED8NGJ] Part C's base paragraph, then E3's Fix B related paragraph ([ap:KLWN5E]: 18 of 18
    cases right, where Part C's own last sentence attached on a restated finding in 3 of 6), then the reply line E3
    used, word for word."""
    assert S.COMBINER_RULES == (
        "Choose two things among the earlier questions.\n\n"
        "`base`: at most one earlier question that the new question repeats or nearly repeats: the same thing asked "
        "again, perhaps in other words, at a later time or with a narrower aim, so that its answer brought up to date "
        "would answer the new question. Choose none when the new question asks for something that answer does not set "
        "out to cover.\n\n"
        "`related`: every other earlier question whose answer looked into what the new question asks, or part of it, "
        "and so holds something the new question needs: a finding, a reading of the code or of a session's history, an "
        "agent's own answer, a public reference, a conclusion on the same matter. An explicit reference always counts "
        '("that", "it", "the previous question", "following up", "as above", "the second one"); a bare reference '
        "usually means the most recent question it fits. An earlier answer that looked into something else is not "
        "related, even when it mentions a name, a record, a file, a number or a fact that the new question also names "
        "or quotes, and even when the new question seems to have learned that from it: the answering agent can find "
        "such a thing again on its own.\n\n"
        'Reply with one JSON object and nothing else: {"base": N or null, "related": [the numbers, oldest first]}, for '
        'example {"base": null, "related": [7]}, {"base": 3, "related": []} or {"base": null, "related": []}.')
    assert S.COMBINER_SYSTEM == ("You link a new question about one AI-agent program to the earlier questions it "
                               "repeats or whose answers looked into what it asks.\nYou select; you never answer, "
                               "rewrite or summarize anything.")  # B2's re-check: never looser than the bar
    assert "select those too" not in S.COMBINER_RULES  # the chain sentence stays out, as E3 tested it


def test_the_gatherer_s_bar_is_the_same_test_as_one_choice_built_from_the_selector_s_own_text():
    """E3's build note 4: the gatherer acts with one manifest line `earlier N`, so it gets the test as one choice; the
    two forms share their text, so they cannot drift."""
    bar = S.COMBINER_BAR
    assert bar.startswith("Attach every earlier question that the new question repeats or nearly repeats: the same thing "
                          "asked again, perhaps in other words, at a later time or with a narrower aim; and every earlier "
                          "question whose answer looked into what the new question asks, or part of it, and so holds "
                          "something the new question needs: ")
    for shared in (S._REPEATS, S._LOOKED_INTO, S._REFERENCES, S._MENTIONS):
        assert shared in bar and shared in S.COMBINER_RULES
    assert "`base`" not in bar and "Reply with" not in bar and "Dan" not in bar
    assert bar.endswith("even when the new question seems to have learned that from it: the answering agent can find "
                        "such a thing again on its own.")


def test_the_headings_are_worded_for_any_asker_and_the_new_test():
    assert S.THREAD_HEAD == (
        "## Earlier questions about this program\n"
        "These earlier questions were asked about this program, by Dan or by its own agents, oldest first. Each is attached\n"
        "with its stored answer verbatim because that answer holds something the new question needs. An earlier answer is a\n"
        "record of what its agent found at the time it was written: carry forward what still holds, and where the source\n"
        "evidence above differs, the evidence wins. Answer the new question; do not repeat the earlier answers.")
    heads = (S.OFFER_HEAD, S.SAFETY_NET_HEAD, S.OLDER_HEAD, S.THREAD_ASKERS)
    for head in heads:
        assert "Dan's" not in head and "follows up" not in head and "thread" not in head, head
    for head in heads[:3]:  # prepare_answer and the gatherer's copy find the thread by THREAD_HEAD's first line
        assert S.THREAD_HEAD.splitlines()[0] not in head and "`earlier N`" in head
    offer, net, older = (" ".join(head.split()) for head in heads[:3])
    assert "attach each one the new question needs, by the bar below" in offer
    assert "the new question needs one of them after all, by the bar below" in net
    assert "the new question may need it; attach it when it meets the bar" in older


def test_the_selector_gets_its_two_choices_and_the_gatherer_its_bar():
    rows = [{"key": "k1", "hint": "How was it archived?", "at": 1.8e9, "entry": stored("x", 0, "A five-minute lag.")}]
    seen = {}

    def write(system, prompt, model, effort):
        seen["prompt"] = prompt
        return {"text": '{"base": null, "related": []}'}
    assert S.combine_questions("How does the five-minute lag bear on CF-241?", rows, "claude-opus-5-5", write=write) == \
        {"base": None, "related": []}
    assert S.COMBINER_RULES in seen["prompt"] and S.COMBINER_BAR not in seen["prompt"]
    row = offered_row(1, "How was it archived?", "A five-minute lag.", "/x/earlier/01.md")
    assert S.COMBINER_BAR in S.elided_block([row]) and S.COMBINER_BAR in S.safety_net_lines([row])


def test_who_asked_reaches_the_combiner_only_when_a_prompt_author_is_involved():
    """K2 ([ap:IFKFO0] §2, §5): a history of Dan's alone gets the combiner prompt it always had; with a prompt author's
    question among the candidates, or asking now, every question says who asked it and the askers' rule follows the
    bar, so Dan's bare follow-up prefers his own antecedent while a clearly relevant author question stays selectable."""
    dans = {"key": "k1", "hint": "What happened in leg 2?", "at": 1.8e9, "entry": stored("x", 0, "Leg 2 failed."),
            "promptAuthor": False}
    authors = {"key": "k2", "hint": "For the Leg 5 prompt: which tests cover the lock?", "at": 1.8e9 + 60,
               "entry": {**stored("y", 0, "Two tests."), "promptAuthor": True}, "promptAuthor": True}
    prompts = []

    def write(system, prompt, model, effort):
        prompts.append(prompt)
        return {"text": '{"related": [1]}'}
    legacy = {name: value for name, value in dans.items() if name != "promptAuthor"}  # a row from before the marker
    S.combine_questions("Following up on that, why?", [legacy], "m", write=write)
    S.combine_questions("Following up on that, why?", [dans], "m", write=write)
    assert prompts[0] == prompts[1] and prompts[0].startswith("These are questions about one program. Below are the 1 ")
    assert "asked by" not in prompts[0] and S.COMBINER_ASKERS not in prompts[0] and "Dan" not in prompts[0]
    assert S.combine_questions("Following up on that, why?", [dans, authors], "m", write=write,
                               asker={"kind": "manager"}) == {"base": None, "related": ["k1"]}
    mixed = prompts[-1]
    assert mixed.startswith("These are questions about one program, asked by Dan or by agents. Below are the 2 ")
    assert mixed.index(S.COMBINER_RULES) < mixed.index(S.COMBINER_ASKERS) < mixed.index("### Earlier question 1")
    assert "· asked by Dan\nQuestion: " + json.dumps("What happened in leg 2?") in mixed
    assert "· asked by the program's prompt author\nQuestion: " + json.dumps(authors["hint"]) in mixed
    assert "### New question · asked by Dan\n" + json.dumps("Following up on that, why?") in mixed
    S.combine_questions("Following up on that, why?", [dans, authors], "m", write=write)
    assert "### New question · asked by not recorded\n" in prompts[-1]
    rule = " ".join(S.COMBINER_ASKERS.split())
    assert "it means Dan's most recent question it fits, not an agent's question asked in between" in rule
    assert "A question that clearly builds on an agent's question chooses it, whoever asks" in rule
    # The author asks now, with only Dan's questions to offer: the new question is marked, and his are too.
    S.combine_questions("For the Leg 6 prompt: what is still owed?", [dans], "m", write=write, author=True)
    assert "### New question · asked by the program's prompt author\n" in prompts[-1]
    assert "· asked by Dan\nQuestion: " in prompts[-1] and S.COMBINER_ASKERS in prompts[-1]


def test_the_gatherer_and_the_answering_agent_see_who_asked_each_earlier_question():
    row = offered_row(1, "What happened in leg 2?", "Leg 2 failed.", "/x/earlier/01.md")
    author = {**offered_row(2, "For the Leg 5 prompt: which tests?", "Two tests.", "/x/earlier/02.md"),
              "promptAuthor": True}
    for block in (S.elided_block([row]), S.safety_net_lines([row])):
        assert S.COMBINER_ASKERS not in block and "asked by" not in block  # Dan's alone: as before
    for block in (S.elided_block([row, author]), S.safety_net_lines([row, author])):
        assert S.COMBINER_ASKERS in block and block.count("asked by the program's prompt author") == 1
        assert block.index(S.COMBINER_BAR) < block.index(S.COMBINER_ASKERS)
    entries = {"k1": {**stored("What happened in leg 2?", 1.8e9, "Leg 2 failed."),
                      "asker": {"kind": "manager", "program": None, "own": False}},
               "k2": {**stored("For the Leg 5 prompt: which tests?", 1.8e9 + 60, "Two tests."), "promptAuthor": True}}
    plain = S.thread_block(entries, ["k1"])["text"]
    assert S.THREAD_ASKERS not in plain and "asked by" not in plain
    both = S.thread_block(entries, ["k1", "k2"])
    assert both["text"].startswith(S.THREAD_HEAD + "\n\n" + S.THREAD_ASKERS + "\n\n### Earlier question 1")
    assert both["text"].count("· asked by the program's prompt author") == 1
    assert both["attached"] == [{"key": "k1", "hint": "What happened in leg 2?", "at": 1.8e9},
                                {"key": "k2", "hint": "For the Leg 5 prompt: which tests?", "at": 1.8e9 + 60}]


def test_every_agent_s_question_is_marked_as_that_agent_s_never_dan_s():
    """[ap:NO3P6I] §1.5 / U9-P1: 'Dan' only when recorded as manager/fork/dan; absent or unknown is 'not recorded'."""
    assert S.asker_label(None) == "not recorded"
    assert S.asker_label({"kind": "unknown"}) == "not recorded"
    assert S.asker_label({"kind": "manager"}) == "Dan"
    assert S.asker_label({"kind": "fork"}) == "Dan"
    assert S.asker_label({"kind": "conductor", "own": True}) == "a Conductor of this program"
    assert S.asker_label({"kind": "worker", "own": False}) == "a worker from outside this program"
    assert S.asker_label({"kind": "helper"}) == "a helper"
    assert S.asker_label({"kind": "lead_seat", "own": True}) == "a lead seat of this program"
    assert S.asker_label({"kind": "inbox", "own": False}) == "the inbox agent from outside this program"
    assert S.asker_label({"kind": "session"}) == "an agent"
    assert S.asker_label({"kind": "prompt_author", "own": False}) == S.AUTHOR_ASKER
    assert S.asker_label({"kind": "auditor"}) == "an agent (auditor)"
    dans = {"key": "k1", "hint": "What happened in leg 2?", "at": 1.8e9, "entry": stored("x", 0, "Leg 2 failed."),
            "asker": None, "promptAuthor": False}
    conductors = {"key": "k2", "hint": "Which tests cover the lock?", "at": 1.8e9 + 60,
                  "entry": stored("y", 0, "Two tests."), "asker": {"kind": "conductor", "own": True}, "promptAuthor": False}
    prompts = []

    def write(system, prompt, model, effort):
        prompts.append(prompt)
        return {"text": '{"base": null, "related": []}'}
    S.combine_questions("And who reviewed it?", [dans, conductors], "m", write=write, asker={"kind": "manager"})
    assert "· asked by a Conductor of this program\nQuestion: " + json.dumps("Which tests cover the lock?") in prompts[-1]
    assert "· asked by Dan\nQuestion: " + json.dumps("What happened in leg 2?") in prompts[-1]
    assert "### New question · asked by Dan\n" in prompts[-1] and S.COMBINER_ASKERS in prompts[-1]
    # An agent asks now, with only Dan's questions to offer: the new question is that agent's, never Dan's.
    S.combine_questions("What does the next leg need?", [dans], "m", write=write,
                        asker={"kind": "worker", "own": False})
    assert "### New question · asked by a worker from outside this program\n" in prompts[-1]
    assert "### New question · asked by Dan" not in prompts[-1] and S.COMBINER_ASKERS in prompts[-1]
    # The gatherer's blocks and the answering agent's thread say the same.
    row = {**offered_row(2, "Which tests cover the lock?", "Two tests.", "/x/earlier/02.md"),
           "asker": {"kind": "conductor", "own": True}}
    for block in (S.elided_block([row]), S.safety_net_lines([row])):
        assert "asked by a Conductor of this program" in block and S.COMBINER_ASKERS in block
    assert "· asked by a helper · " in S._net_line({**row, "asker": {"kind": "helper"}})
    older = {**row, "record": "/x/r.json", "asker": {"kind": "worker", "own": False}}
    assert "asked by a worker from outside this program · " in S.older_lines([older])
    entries = {"k1": {**stored("What happened in leg 2?", 1.8e9, "Leg 2 failed."),
                      "asker": {"kind": "manager", "program": None, "own": False}},
               "k2": {**stored("Which tests cover the lock?", 1.8e9 + 60, "Two tests."),
                      "asker": {"kind": "conductor", "program": "[ap:PROGRM]", "own": True}}}
    plain = S.thread_block(entries, ["k1"])["text"]
    assert S.THREAD_ASKERS not in plain and "asked by" not in plain  # Dan's Manager: his
    both = S.thread_block(entries, ["k1", "k2"])["text"]
    assert both.startswith(S.THREAD_HEAD + "\n\n" + S.THREAD_ASKERS + "\n\n### Earlier question 1")
    assert both.count("· asked by a Conductor of this program\n") == 1
    record = {"question": "Old?", "answer": "Old answer.", "answeredAt": 1.7e9,
              "asker": {"kind": "helper", "program": "[ap:OTHER1]", "own": False}}
    swept = S.thread_block({}, ["k9"], {"k9": record})["text"]
    assert "· asked by a helper from outside this program\n" in swept and S.THREAD_ASKERS in swept


def test_an_agent_s_question_is_headed_as_that_agent_s_and_dan_s_as_always():
    plain = S.build_prompt(evidence(), now=1, hint="What is owed?")
    assert plain.endswith("## Dan's summary focus (JSON string)\n" + json.dumps("What is owed?"))
    assert S.build_prompt(evidence(), now=1, hint="What is owed?", asker=None) == plain
    agent = S.build_prompt(evidence(), now=1, hint="What is owed?", asker={"kind": "conductor", "own": True})
    assert agent == plain.replace("## Dan's summary focus (JSON string)",
                                  "## The question (JSON string), asked by a Conductor of this program")
    assert "Dan's summary focus" not in agent
    assert S.question_head("#", None) == "# Dan's question (JSON string)"
    assert S.question_head("#", {"kind": "prompt_author"}) == "# The question (JSON string), asked by " + S.AUTHOR_ASKER


def three_big_answers():
    big = lambda tag: f"{tag} " + "z" * 50_000  # about 23K estimated tokens each
    mgr = {"kind": "manager", "program": None, "own": False}
    return big, {"k1": {**stored("First?", 1.8e9, big("ONE")), "asker": mgr},
                 "k2": {**stored("Second? é", 1.8e9 + 60, big("TWO")), "asker": mgr},
                 "k3": {**stored("Third?", 1.8e9 + 120, big("THREE")), "asker": mgr}}


def test_the_sealed_question_combiner_is_gone_and_the_whole_answer_form_is_byte_identical_to_before():
    """[ap:UZA2ED] §4: combine_questions keeps only its whole-answer form and thread_block loses its cap; the sealed
    combiner's knobs (1.5K previews, low effort, 120 s, the 60K cap) are gone. Digests taken on main 5755145 with
    tool mode's form (preview=None, effort xhigh; thread_block tools=True): the prompt and block are unchanged. The
    prompt's digest moved by the bar's shared-fact sentence ([ap:5AUN6B]; the old bar put back gives the old digest
    63a4c326…), then by B2's selector ([ap:NO3P6I] §1.7: the base and related rules, the reply line, the asker-neutral
    system line and intro, and the `answered with N attached` mark; B1's text put back gives 95af4155…)."""
    import inspect
    import oc_view_cache as C
    assert {"preview"} & set(inspect.signature(S.combine_questions).parameters) == set()
    assert {"cap", "tools"} & set(inspect.signature(S.thread_block).parameters) == set()
    assert not any(hasattr(S, name) for name in ("COMBINER_EFFORT", "COMBINER_SECONDS", "_PREVIEW"))
    assert not any(hasattr(C, name) for name in ("THREAD_PREVIEW", "THREAD_CAP_TOKENS"))
    rows = [{"key": "k1", "hint": "What happened in leg 2?", "at": 1.8e9, "entry": stored("x", 0, "A" * 2000)},
            {"key": "k2", "hint": "Why did it fail?\nAnd é \U0001F4C7?", "at": 1.8e9 + 60,
             "entry": {**stored("y", 0, "B" * 100), "thread": {"related": ["k1"]}}}]
    seen = {}

    def write(system, prompt, model, effort):
        seen.update(system=system, prompt=prompt, model=model, effort=effort)
        return {"text": '{"related": [1]}'}
    assert S.combine_questions("Following up on that, who fixed it?", rows, "claude-opus-5-5", title="Unit 4",
                               effort="xhigh", write=write) == {"base": None, "related": ["k1"]}
    assert hashlib.sha256((seen["system"] + "\x00" + seen["prompt"]).encode("utf-8")).hexdigest() == \
        "853d979a66fe65f3aff8a81e0d77c335a3f894e9e35f887879fdb8d1dcff6bc8"
    assert (seen["model"], seen["effort"]) == ("claude-opus-5-5", "xhigh")
    _big, entries = three_big_answers()
    block = S.thread_block(entries, ["k1", "k2", "k3"])
    assert hashlib.sha256(json.dumps(block, sort_keys=True).encode("utf-8")).hexdigest() == \
        "ed32c41608c1648adeae7ace1c84903f9c5439a1aab47870d008d6d5c440dd5f"  # B2's THREAD_HEAD (was f41c4824…)


def test_tool_mode_s_combiner_reads_whole_answers_within_a_limit_scaled_with_its_prompt_and_level():
    long = "A" * 9_000 + " THE END OF THE FIRST ANSWER"
    rows = [{"key": "k1", "hint": "What happened in leg 2?", "at": 1.8e9, "entry": stored("x", 0, long)},
            {"key": "k2", "hint": "Why did it fail?", "at": 1.8e9 + 60, "entry": stored("y", 0, "B" * 100)}]
    seen = []

    def write(system, prompt, model, effort):
        seen.append({"system": system, "prompt": prompt, "model": model, "effort": effort})
        return {"text": '{"related": [1]}'}
    assert S.combine_questions("And then?", rows, "claude-opus-5-5", effort="xhigh", write=write) == \
        {"base": None, "related": ["k1"]}
    prompt = seen[0]["prompt"]
    assert 'Question: "What happened in leg 2?"\nAnswer:\n' + long + "\n\n### Earlier question 2" in prompt
    assert "Answer begins" not in prompt and "B" * 100 in prompt
    assert "each with the time it was answered and its stored answer, whole; then the new question." in prompt
    assert S.COMBINER_RULES in prompt and seen[0]["system"] == S.COMBINER_SYSTEM  # the same bar and JSON reply
    assert (seen[0]["model"], seen[0]["effort"]) == ("claude-opus-5-5", "xhigh")
    S.combine_questions("And then?", rows, "claude-opus-5-5", effort="low", write=write)
    assert seen[1]["effort"] == "low"
    huge = [{**rows[0], "entry": stored("x", 0, "C" * 600_000)}]
    S.combine_questions("And then?", huge, "claude-opus-5-5", effort="max", write=write)
    assert seen[2]["effort"] == "max" and "C" * 600_000 in seen[2]["prompt"]


def test_combiner_choice_defaults_to_opus_at_xhigh_and_refuses_anything_but_a_claude_call():
    assert S.TOOL_COMBINER_MODEL == "claude-opus-5-5:xhigh"
    assert S.combiner_choice() == S.combiner_choice(None) == ("claude-opus-5-5", "xhigh")
    assert S.combiner_choice("claude-opus-5-5:low") == ("claude-opus-5-5", "low")
    assert S.combiner_choice("claude-haiku-5-5") == ("claude-haiku-5-5", "xhigh")  # an unsuffixed model: xhigh
    assert S.combiner_choice(" claude-sonnet-5-5:MAX ") == ("claude-sonnet-5-5", "max")
    # D2 shared writer grammar also accepts OpenCode provider/model references.
    assert S.combiner_choice("openai/gpt-6.1:high") == ("openai/gpt-6.1", "high")
    for bad in ("gpt-6.1", "claude-opus-5-5:extreme", "deepseek-v4-flash:max"):
        with pytest.raises(ValueError, match="invalid combiner model"):
            S.combiner_choice(bad)


def offered_row(n, question, text, path):
    return {"n": n, "key": f"k{n}", "question": question, "at": 1.8e9 + 60 * n, "characters": len(text),
            "path": path, "text": text}


def test_elided_block_shows_each_long_answer_s_head_and_tail_around_the_path_of_its_whole_text():
    at_the_line = "W" * 4_000
    over_it = "a" * 4_001
    long = "H" * 2_500 + "M" * 1_501 + "T" * 1_000
    rows = [offered_row(1, "First?", at_the_line, "/x/earlier/01.md"),
            offered_row(2, "Second?\nTwo lines", long, "/x/earlier/02.md"),
            offered_row(3, "Third?", over_it, "/x/earlier/03.md")]
    block = S.elided_block(rows)
    head = S.OFFER_HEAD.format(chars=4_000, head=2_500, tail=1_000)
    assert block.startswith(head + "\n\n" + S.COMBINER_BAR + "\n\n### Earlier question 1 · answered ")
    assert head.startswith("## Earlier questions: yours to choose\n") and "`earlier N`" in head and "Dan" not in head
    assert "4,000" in head and "2,500" in head and "1,000" in head
    assert 'Question (JSON string): "First?"\n\nAnswer (verbatim):\n' + at_the_line + "\n\n### Earlier question 2" in block
    assert ('Question (JSON string): "Second?\\nTwo lines"\n\nAnswer (verbatim, its middle elided):\n' + "H" * 2_500
            + "\n… [1,501 characters elided: the whole answer is at /x/earlier/02.md] …\n" + "T" * 1_000) in block
    assert "M" * 10 not in block
    assert block.endswith("a" * 2_500 + "\n… [501 characters elided: the whole answer is at /x/earlier/03.md] …\n"
                          + "a" * 1_000)
    assert block.index("Earlier question 1 ·") < block.index("Earlier question 2 ·") < block.index("Earlier question 3 ·")
    assert S.elided_block([]) == ""


def test_safety_net_lines_give_one_line_per_unattached_candidate_with_number_time_question_size_and_path():
    question = "Q" * 250 + "\nits second line"
    rows = [offered_row(2, "Short?", "x" * 12_345, "/x/earlier/02.md"),
            offered_row(5, question, "y" * 10, "/x/earlier/05.md")]
    text = S.safety_net_lines(rows)
    assert text.startswith(S.SAFETY_NET_HEAD + "\n\n" + S.COMBINER_BAR + "\n\n")
    lines = text.split("\n\n")[-1].split("\n")
    assert lines == [f'- `earlier 2` · answered {S._asked(1.8e9 + 120)} · "Short?" · 12,345 characters · /x/earlier/02.md',
                     f'- `earlier 5` · answered {S._asked(1.8e9 + 300)} · "{"Q" * 200}…" · 10 characters · /x/earlier/05.md']
    assert "`earlier N`" in S.SAFETY_NET_HEAD and S.safety_net_lines([]) == ""


def test_tool_mode_gathered_lands_after_the_card_and_the_packet_before_the_newest_messages():
    """build_prompt(gathered=): the gatherer's outside hand-off (contract [ap:547BDB] §2), piece 8."""
    card = {"purpose": {"text": "Why it exists.", "at": 1}, "result": {"text": "Old HALT", "at": 2}}
    common = dict(card=card, current={"text": "The current Conductor resolved it."}, hint="Why?", now=123,
                  state="running; 1 session(s) busy now", thread="## Earlier questions in this thread\nOne.")
    prompt = S.build_prompt(evidence(), gathered="Outside body: the code now.", **common)
    part = S.GATHERED_HEAD + "\n" + S.GATHERED_FIRST_LINE + "\n\nOutside body: the code now."
    assert S.GATHERED_HEAD == "## Gathered for this question" and prompt.count(S.GATHERED_HEAD) == 1
    assert S.GATHERED_FIRST_LINE == ("What the gatherer brought from outside the packet for this question: records "
                                     "whole or windowed, its own labelled summaries, and the answers it got from the "
                                     "program's agents (each that agent's word).")
    assert "\n\n" + part + "\n\n" in prompt
    offsets = [prompt.index(x) for x in ("Old HALT", "Report -001", "Whole Ledger", S.GATHERED_HEAD,
                                         "## Current observed execution", "The current Conductor resolved it.",
                                         "## Source coverage", "Now: 123", "## Earlier questions", "## Dan's summary focus")]
    assert offsets == sorted(offsets)
    # Without it (None, empty or blank) the prompt is byte-identical to today's.
    plain = S.build_prompt(evidence(), **common)
    assert S.build_prompt(evidence(), gathered=None, **common) == plain == S.build_prompt(evidence(), gathered=" \n", **common)
    assert prompt.replace(part + "\n\n", "") == plain
    assert hashlib.sha256(S.build_prompt(evidence(), card=card, hint=None, now=1).encode()).hexdigest() == hashlib.sha256(
        S.build_prompt(evidence(), card=card, hint=None, now=1, gathered=None).encode()).hexdigest()


def test_combine_questions_prefers_structured_output_and_strict_json_decoding():
    rows = [{"key": f"k{n}", "hint": f"Question {n}?", "at": 1.8e9 + n, "entry": stored("x", 0, f"Answer {n}.")}
            for n in (1, 2)]
    assert S.combine_questions(
        "Follow-up?", rows, "m",
        write=lambda *a, **k: {"structured_output": {"base": 1, "related": [2]}, "text": "ignored"},
    ) == {"base": "k1", "related": ["k2"]}
    assert S.combine_questions(
        "Follow-up?", rows, "m",
        write=lambda *a, **k: {"text": 'Note: {"unrelated": true}\n{"base": null, "related": [2]} trailing }'},
    ) == {"base": None, "related": ["k2"]}
