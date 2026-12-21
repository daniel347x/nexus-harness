"""A recorded usable answer wins even when its optional usage source cannot be read."""
import asyncio
import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view_answer as answering


@pytest.mark.parametrize("unchecked", [None, "", "The phone check remains unchecked.\n"])
@pytest.mark.parametrize("phase", ["done", "attention", "gone", "stopped"])
def test_a_recorded_answer_is_used_without_chat_or_usage_proof(tmp_path, monkeypatch, unchecked, phase):
    answer = tmp_path / "answer.md"
    answer.write_text("OK", encoding="utf-8")
    gaps = tmp_path / "unchecked.md"
    if unchecked is not None:
        gaps.write_text(unchecked, encoding="utf-8")
    row = {
        "rung": 0, "agent": "quick-opus55-xhigh", "model": "anthropic/claude-opus-5-5#xhigh",
        "variant": "xhigh", "session": "cc-11111111-2222-4333-8444-555555555555", "socket": "[ap:ANSWER]",
        "startedAt": 1, "end": {"phase": phase, "category": None if phase == "done" else "native error"},
        "deliverable": str(answer), "unchecked": str(gaps), "nudged": False,
        "reasons": [] if phase == "done" else ["A provider sentence never seen before."],
    }
    run = {"scratch": str(tmp_path), "programless": True,
           "seatChoices": {"answerer": [row["agent"]]}, "seats": {"answerer": [row]}}

    def unavailable(*args, **kwargs):
        raise RuntimeError("The native usage source cannot be read.")

    class FakeRoom:
        def session(self, sid, *, live=False):
            assert sid == row["session"]
            return {
                "ok": True,
                "data": {
                    "id": sid,
                    "engine": "claude",
                    "model": "anthropic/claude-opus-5-5",
                    "variant": "xhigh",
                    "login": None,
                    "context_window": None,
                },
            }

    monkeypatch.setattr(answering, "read_conversation", unavailable)
    monkeypatch.setattr(answering, "model_window", lambda model, **kw: 1_000_000)
    monkeypatch.setattr(answering.research, "_start_one", lambda *a, **kw: pytest.fail("The seat already ended."))

    async def progress(**changes):
        run.update(copy.deepcopy(changes))  # The real owner replaces its in-memory receipt too.

    result = asyncio.run(answering.answer(run, "The material.", wf=object(), progress=progress, room=FakeRoom()))
    assert result["status"] == "ready"
    assert "OK" in result["text"]
    assert result["answerer"]["usageUnavailable"] == "The native usage source cannot be read."
    assert result["usage"]["input"] is None
    header = answering.answerer_line(result["answerer"])
    assert "native usage unavailable" in header and "0 tool calls" not in header and "total input: 0" not in header
    if phase != "done":
        assert "· incomplete (native error)" in header
    else:
        assert "· incomplete" not in header
    assert run["seats"]["answerer"][0]["usable"] is True
    if unchecked is not None:
        assert result["answerer"]["partialReason"] == "unchecked"
        assert result["text"].endswith(unchecked)
    elif phase != "done":
        assert result["answerer"]["partialReason"] == "native error"
    else:
        assert result["text"] == "OK" and "partialReason" not in result["answerer"]


@pytest.mark.parametrize("category", ["closed", "stopped"])
def test_answerer_line_marks_stopped_phase_categories_incomplete(category):
    header = answering.answerer_line(
        {
            "model": "gemini-4-neon",
            "effort": "xhigh",
            "agent": "quick-neon-xhigh",
            "backend": "antigravity",
            "usageUnavailable": "unavailable",
            "timing": "not known",
            "end": {"phase": "stopped", "category": category},
        }
    )
    assert f"· incomplete ({category})" in header
