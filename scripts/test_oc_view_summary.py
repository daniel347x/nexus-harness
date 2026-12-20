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


def test_prompt_stable_orientation_history_then_overlays_current_and_now():
    card = {"purpose": {"text": "Why it exists.", "at": 1}, "result": {"text": "Old HALT", "at": 2}}
    prompt = S.build_prompt(evidence(), card=card, current={"text": "The current Conductor resolved it."}, now=123)
    # The card heads the frame whole (its Result a dated snapshot), as the packet's orientation carries it.
    offsets = [prompt.index(x) for x in ("Why it exists.", "### Card Result/Owed (dated snapshot)", "Old HALT",
                                        "SkyView and current Brief", "Report -001", "Whole Ledger",
                                        "The current Conductor resolved it.", "Now: 123")]
    assert offsets == sorted(offsets)


def test_no_whole_prompt_head_crop():
    bundle = evidence()
    bundle["history"] = "Beginning of journey\n" + "x" * 350000 + "\nHistorical end"
    ordinary = S.build_prompt(bundle, current="Current tip", now=1)
    assert "Beginning of journey" in ordinary and "Historical end" in ordinary and "Current tip" in ordinary
    assert "[cut at" not in ordinary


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
                                         "ageSeconds": 100},
              "live": {"asOf": 200, "since": 140, "text": "Live messages", "messages": [{"at": 199, "text": "Newest"}]},
              "update": {"runId": "a" * 32, "mode": "summary", "state": "summarizing", "kind": "full", "startedAt": 190,
                         "markers": ["[ap:WAITAP]"], "nextAutomaticAt": None}, "_json": True}
    wire = S.summary_wire(result)
    assert wire["at"] == 100000 and wire["model"] == "original-writer" and wire["effort"] == "medium"
    assert wire["live"]["messages"][0]["at"] == 199000 and wire["cache"]["ageSeconds"] == 100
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


def test_an_agent_s_question_is_headed_as_that_agent_s_and_dan_s_as_always():
    assert S.question_head("##", {"kind": "conductor", "own": True}) == (
        "## The question (JSON string), asked by a Conductor of this program"
    )
    assert S.question_head("#", None) == "# Dan's question (JSON string)"
    assert S.question_head("#", {"kind": "prompt_author"}) == "# The question (JSON string), asked by " + S.AUTHOR_ASKER
