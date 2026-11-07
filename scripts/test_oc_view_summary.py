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


@pytest.mark.parametrize("reply", ["", "   ", None])
def test_empty_answer_is_not_ready(monkeypatch, reply):
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda *a, **k: {"text": reply}))
    result = S.summarize_one("Evidence", "claude-opus-5-5", "high")
    assert result["status"] == "unavailable" and result["at"] is None and result["text"] is None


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
