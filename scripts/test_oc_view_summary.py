"""Story prompt, single sealed writer and additive projections; cache/cadence live in their own owner tests."""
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
    offsets = [prompt.index(x) for x in ("Why it exists.", "SkyView and current Brief", "Report -001", "Whole Ledger",
                                        "Old HALT", "The current Conductor resolved it.", "Now: 123", "## Dan's summary focus")]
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


@pytest.mark.parametrize("hint", [None, "", " \n\t", "What remains?"])
def test_sealed_writer_one_call_real_provenance_and_no_prompt_hash_cache(monkeypatch, hint):
    calls = []
    def write(system, prompt, model, effort, limit):
        calls.append((system, prompt, model, effort, limit))
        return {"text": "FOR: Purpose.\n\nTHE STORY SO FAR: Built.\n\nSTATUS: Reviewing.", "model": "actual-writer",
                "effort": "high", "account": "fixture", "seconds": 3.2, "usage": {"input_tokens": 10}}
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    monkeypatch.setattr(S.time, "time", lambda: 123)
    answer = S.summarize_one("Actual selected sources", "claude-opus-5-5", "medium", hint=hint)
    assert len(calls) == 1 and calls[0][-1] == S.CALL_SECONDS == 180
    assert calls[0][0] == S.SYSTEM + (S.FOCUS_SYSTEM if hint and hint.strip() else "")
    assert answer["at"] == 123 and answer["model"] == "actual-writer" and answer["effort"] == "high"
    assert answer["account"] == "fixture" and not answer["cached"]


@pytest.mark.parametrize("effort,seconds", [("medium", 180), ("high", 180), ("xhigh", 540), ("max", 900), (None, 180)])
def test_writer_time_limit_grows_with_level(monkeypatch, effort, seconds):
    calls = []
    def write(system, prompt, model, effort, limit):
        calls.append(limit)
        return {"text": "FOR: P.\n\nTHE STORY SO FAR: B.\n\nSTATUS: R.", "model": "w", "effort": effort}
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    S.summarize_one("Small evidence", "claude-opus-5-5", effort)
    assert calls == [seconds] and S.call_limit("Small evidence", effort) == seconds


@pytest.mark.parametrize("reply", ["", "   ", None])
def test_empty_answer_is_not_ready(monkeypatch, reply):
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda *a, **k: {"text": reply}))
    result = S.summarize_one("Evidence", "claude-opus-5-5", "high")
    assert result["status"] == "unavailable" and result["at"] is None and result["text"] is None


def test_the_writer_s_time_limit_grows_with_a_large_prompt_so_size_never_stops_it(monkeypatch):
    limits = []
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda *a, limit: limits.append(limit) or {"text": "FOR: ok"}))
    for size in (1_000, 440_000, 1_154_000, 1_540_000):  # about 455, 200K, 525K and 700K estimated tokens
        assert S.summarize_one("x" * size, "claude-opus-5-5", "high")["status"] == "ready"
    assert limits == [180, 180, 473, 630]


def test_writer_failure_is_explicit_not_a_core_failure(monkeypatch):
    def fail(*a, **k):
        raise RuntimeError("Fixture transport unavailable")
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=fail))
    assert "Fixture transport" in S.summarize_one("Evidence", "claude-opus-5-5", "high")["error"]


def test_wire_additions_keep_original_types_and_actual_fallback_clocks():
    result = {"status": "ready", "text": "Earlier base\n\nLive messages", "at": 100, "cached": True,
              "model": "original-writer", "effort": "medium", "seconds": 2, "usage": {}, "error": None,
              "mode": "research", "cache": {"displayed": {"mode": "summary", "hint": None}, "focusMatched": False,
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
    monkeypatch.setenv("OC_VIEW_SUMMARY_MODEL", "claude-haiku-5-5")
    assert S.model_choice() == ("claude-haiku-5-5", "medium")


def test_pane_writer_is_imported_read_only():
    writer = S._writer()
    assert callable(writer.write) and writer.MODEL.fullmatch("claude-opus-5-5")


def stored(hint, at, text):
    return {"hint": hint, "account": {"status": "ready", "text": text, "at": at}}


def test_thread_block_attaches_verbatim_oldest_first_and_drops_oldest_past_the_cap():
    big = lambda tag: f"{tag} " + "z" * 50_000  # about 23K estimated tokens each
    entries = {"k1": stored("First?", 1.8e9, big("ONE")), "k2": stored("Second?", 1.8e9 + 60, big("TWO")),
               "k3": stored("Third?", 1.8e9 + 120, big("THREE"))}
    block = S.thread_block(entries, ["k1", "k2", "k3"], cap=60_000)
    assert [row["key"] for row in block["attached"]] == ["k2", "k3"]
    assert [row["key"] for row in block["dropped"]] == ["k1"] and "oldest first" in block["dropped"][0]["reason"]
    assert block["dropped"][0]["tokens"] > 20_000 and block["related"] == ["k1", "k2", "k3"]
    text = block["text"]
    assert text.startswith(S.THREAD_HEAD) and "ONE " not in text and big("TWO") in text and big("THREE") in text
    assert text.index("Earlier question 1") < text.index('"Second?"') < text.index("Earlier question 2") < text.index('"Third?"')
    # The newest is always kept, however large; a question no longer stored is recorded, not invented.
    alone = S.thread_block({"k3": entries["k3"]}, ["gone", "k3"], cap=1_000)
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


def test_combine_questions_sends_previews_in_order_and_selects_by_number():
    rows = [{"key": "k1", "hint": "What happened in leg 2?", "at": 1.8e9, "entry": stored("x", 0, "A" * 2000)},
            {"key": "k2", "hint": "Why did it fail?", "at": 1.8e9 + 60,
             "entry": {**stored("y", 0, "B" * 100), "thread": {"related": ["k1"]}}}]
    seen = {}
    def write(system, prompt, model, effort, limit):
        seen.update(system=system, prompt=prompt, model=model, effort=effort, limit=limit)
        return {"text": 'Selected.\n{"related": [2, 1, 9, true, "1"]}'}
    assert S.combine_questions("Following up on that, who fixed it?", rows, "claude-opus-5-5", title="Unit 4",
                               write=write) == ["k2", "k1"]
    prompt = seen["prompt"]
    assert (seen["model"], seen["effort"], seen["limit"]) == ("claude-opus-5-5", S.COMBINER_EFFORT, S.COMBINER_SECONDS)
    assert "never answer, rewrite or summarize" in seen["system"] and "Mere\noverlap of topic does not count" in prompt
    assert "A" * 1500 + " …" in prompt and "A" * 1501 not in prompt and "B" * 100 in prompt
    assert prompt.index('"What happened in leg 2?"') < prompt.index('"Why did it fail?"') < prompt.index("### New question")
    assert "Earlier question 2 · answered 2027-01-15" in prompt and "it followed up on 1" in prompt
    assert prompt.rstrip().endswith(json.dumps("Following up on that, who fixed it?"))
    assert S.combine_questions("New", rows, "m", write=lambda *a, **k: {"text": '{"related": []}'}) == []
    with pytest.raises(ValueError):
        S.combine_questions("New", rows, "m", write=lambda *a, **k: {"text": "Probably the second one."})
