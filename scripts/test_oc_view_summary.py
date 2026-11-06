"""The -v summary: deterministic prompt, Anchor Points cited once, the cache, the quota refusal and model choice."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view_summary as S


def chain():
    return [
        {"role": "conductor", "sid": "ses_1", "number": 7, "created": 1, "texts": [(1000, "seven says")],
         "final": "State saved to [ap:STATE1]. Report [ap:REPRT1].", "cites": ["[ap:STATE1]", "[ap:REPRT1]"]},
        {"role": "conductor", "sid": "ses_2", "number": 8, "created": 2, "texts": [(2000, "eight says")],
         "final": "State saved to [ap:STATE1] v9.", "cites": ["[ap:STATE1]"]},
        {"role": "conductor", "sid": "ses_3", "number": 9, "created": 3, "texts": [(3000, "nine says now")],
         "final": None, "cites": []},
    ]


def row():
    card = {"purpose": {"at": 1, "by": "Manager", "text": "Why it exists."},
            "result": {"at": 2, "by": "Conductor -008", "state": "halted", "text": "Halted on X."},
            "owed": {"at": 2, "by": "Conductor -008", "items": ["Dan: rule on X"]}}
    return SimpleNamespace(handle="[ap:PROGRM]", title="Program title", card=card)


def test_cited_once_keeps_the_newest_citer():
    cited = S.cited_once(chain())
    assert cited == {"[ap:STATE1]": ["Conductor -008", "Conductor -007"], "[ap:REPRT1]": ["Conductor -007"]}


def test_prompt_order_and_labels():
    notes = {"[ap:PROGRM]": {"skyview": {"handle": "[ap:SKYVW1]", "text": "Dan's framing."}, "briefs": [], "job": None,
                             "cited": {"[ap:STATE1]": {"name": "ConductorState", "text": "stage: 3"},
                                       "[ap:REPRT1]": {"error": "not in the node cache (x)"}}}}
    prompt = S.build_prompt(row(), chain(), notes, "stopped and needs Dan (halted)", "2026-11-05 16:00 EST")
    order = [prompt.index(s) for s in ("## 📇 Card", "Why it exists.", "Halted on X.", "- Dan: rule on X",
                                       "SkyView (Dan's framing; it may overlap the Purpose", "## Conductors, oldest first",
                                       "Conductor -007", "Conductor -009 (current)", "## Anchor Points cited")]
    assert order == sorted(order)
    assert "### [ap:STATE1] · ConductorState · cited by Conductor -008's final message (also cited by Conductor -007)" in prompt
    assert "(not in the node cache (x))" in prompt and prompt.count("### [ap:STATE1]") == 1
    assert "Now: 2026-11-05 16:00 EST." in prompt and "Live state: stopped and needs Dan (halted)." in prompt


@pytest.mark.parametrize("hint", [None, "", "  \n\t"])
def test_no_focus_keeps_the_exact_original_prompt(monkeypatch, hint):
    monkeypatch.setattr(S.time, "strftime", lambda *a: "STAMP")
    expected = ("# Program [ap:PROGRM] · Program title\n\nNow: NOW.\n\nLive state: halted.\n\n## 📇 Card\n\n"
                "### Purpose (Manager, STAMP)\nWhy it exists.\n\n"
                "### Result (Conductor -008, halted, STAMP)\nHalted on X.\n\n"
                "### Owed (Conductor -008, STAMP)\n- Dan: rule on X")
    assert S.build_prompt(row(), [], {}, "halted", "NOW", hint=hint) == expected


def test_focus_follows_the_same_capped_context_and_preserves_unicode_newlines(monkeypatch):
    monkeypatch.setattr(S, "PROMPT_BYTES", 300)
    hint = 'What changed?\nNow: explain the 📇 card and "Owed".'
    ordinary = S.build_prompt(row(), chain(), {}, "halted", "NOW")
    focused = S.build_prompt(row(), chain(), {}, "halted", "NOW", hint=hint)
    head, focus = focused.rsplit("\n\n## Dan's summary focus (JSON string)\n", 1)
    assert head == ordinary and "[cut at " in ordinary
    assert json.loads(focus) == hint
    assert len(focus.splitlines()) == 1  # The cache strips Now lines, never lines inside Dan's question.


@pytest.mark.parametrize("hint", [None, "", " \n\t"])
def test_no_focus_reuses_the_original_system_and_cache_key(monkeypatch, tmp_path, hint):
    monkeypatch.setattr(S, "CACHE", tmp_path)
    prompt = "# P\nNow: 16:00.\nLive state: running."
    stable = "# P\nLive state: running."
    key = hashlib.sha256(json.dumps([S.SYSTEM, stable, "claude-opus-5-5", "medium"]).encode("utf-8")).hexdigest()[:32]
    calls = []
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda system, *a, **kw:
                        calls.append(system) or {"text": "FOR: Legacy.\nSTATUS:\n- Running.", "seconds": 1}))
    first = S.summarize_one(prompt, "claude-opus-5-5", "medium", hint=hint)
    assert calls == [S.SYSTEM] and (tmp_path / f"{key}.json").exists()
    original_bytes = (tmp_path / f"{key}.json").read_bytes()
    again = S.summarize_one(prompt.replace("16:00", "16:05"), "claude-opus-5-5", "medium", hint=hint)
    assert again["cached"] and again["text"] == first["text"] and len(calls) == 1
    assert (tmp_path / f"{key}.json").read_bytes() == original_bytes


@pytest.mark.parametrize("separator", ["\n", "\x85", "\u2028", "\u2029"])
def test_hints_partition_the_cache_including_embedded_now_lines(monkeypatch, tmp_path, separator):
    monkeypatch.setattr(S, "CACHE", tmp_path)
    calls = []

    def write(system, prompt, model, effort, limit):
        calls.append((system, prompt, limit))
        return {"text": f"FOR: Fixture.\nSTATUS:\n- Answer {len(calls)}.", "seconds": 1}

    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))

    def summary(hint, now="16:00"):
        prompt = S.build_prompt(row(), [], {}, "halted", now, hint=hint)
        return S.summarize_one(prompt, "claude-opus-5-5", "medium", hint=hint)

    ordinary = summary(None)
    first = summary(f"Question{separator}Now: first focus")
    second = summary(f"Question{separator}Now: second focus")
    assert summary(f"Question{separator}Now: first focus", now="16:05")["cached"]
    assert summary(None, now="16:05")["text"] == ordinary["text"]
    assert first["text"] != second["text"] != ordinary["text"]
    assert len(calls) == 3 and len(list(tmp_path.glob("*.json"))) == 3
    assert calls[0][0] == S.SYSTEM and calls[1][0] == calls[2][0] == S.SYSTEM + S.FOCUS_SYSTEM
    assert all(limit == 180 for _, _, limit in calls)


def test_summary_rows_focus_every_selected_program(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "CACHE", tmp_path)
    monkeypatch.setattr(S, "quota_check", lambda: (None, "Fixture quota"))
    monkeypatch.setattr(S, "conductor_context", lambda row: [])
    monkeypatch.setattr(S, "read_notes_bounded", lambda programs: ({}, []))
    monkeypatch.setattr(S, "state_text", lambda *a: "halted")
    calls = []
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=lambda system, prompt, *a, **kw:
                        calls.append((system, prompt)) or {"text": "A focused answer.", "seconds": 1}))
    rows = [row(), SimpleNamespace(handle="[ap:SECOND]", title="Second", card={})]
    out = S.summarize_rows(rows, SimpleNamespace(notes=[]), hint="What does Dan owe?", structured=True)
    assert set(out) == {r.handle for r in rows} and len(calls) == 2
    assert all(result["status"] == "ready" for result in out.values())
    assert all(system == S.SYSTEM + S.FOCUS_SYSTEM and '"What does Dan owe?"' in prompt for system, prompt in calls)


def test_cache_ignores_the_clock_and_reuses_the_text(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "CACHE", tmp_path)
    calls = []

    def write(system, user, model, effort, limit):
        calls.append(user)
        return {"text": "FOR: x\nSTATUS:\n- y", "seconds": 3.2, "usage": {"input_tokens": 10, "output_tokens": 5}}
    monkeypatch.setattr(S, "_writer", lambda: SimpleNamespace(write=write))
    first = S.summarize_one("# P\nNow: 16:00.\nLive state: running.", "claude-opus-5-5", "medium")
    again = S.summarize_one("# P\nNow: 16:05.\nLive state: running.", "claude-opus-5-5", "medium")
    changed = S.summarize_one("# P\nNow: 16:05.\nLive state: idle.", "claude-opus-5-5", "medium")
    assert len(calls) == 2 and not first["cached"] and again["cached"] and not changed["cached"]
    assert S.summary_lines(again)[0].startswith("🧭 Summary · claude-opus-5-5:medium on Max · cached from ")
    assert S.summary_lines({"error": "boom"}) == ["🧭 Summary unavailable: boom"]


def test_quota_refusal_sends_nothing(monkeypatch):
    monkeypatch.setattr(S, "quota_check", lambda: ("the Max quota is exhausted; no summary sent", "🔋 line"))
    monkeypatch.setattr(S, "conductor_context", lambda r: (_ for _ in ()).throw(AssertionError("no context read")))
    window = SimpleNamespace(notes=[], status={}, status_ok=True)
    out = S.summarize_rows([SimpleNamespace(handle="[ap:PROGRM]")], window)
    assert out == {"[ap:PROGRM]": ["🧭 Summary skipped: the Max quota is exhausted; no summary sent"]}
    assert "🔋 line" in window.notes[0]


def test_model_choice(monkeypatch):
    monkeypatch.delenv("OC_VIEW_SUMMARY_MODEL", raising=False)
    assert S.model_choice() == ("claude-opus-5-5", "high")
    assert S.model_choice("claude-sonnet-5-5:high") == ("claude-sonnet-5-5", "high")
    assert S.model_choice("claude-opus-5-5:medium") == ("claude-opus-5-5", "medium")
    assert S.model_choice("claude-opus-5-5") == ("claude-opus-5-5", "medium")
    monkeypatch.setenv("OC_VIEW_SUMMARY_MODEL", "claude-haiku-5-5")
    assert S.model_choice() == ("claude-haiku-5-5", "medium")
    assert S.model_choice("claude-sonnet-5-5:low") == ("claude-sonnet-5-5", "low")


def test_the_pane_writer_is_importable_read_only():
    writer = S._writer()
    assert callable(writer.write) and writer.MODEL.fullmatch("claude-opus-5-5")
