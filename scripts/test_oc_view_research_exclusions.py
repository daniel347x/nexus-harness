"""Targeted contract tests for Boom scope gate, live per-stage exclusions, and standalone Neon deliverable."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class _ScopeRoom:
    """In-memory Room double for Boom scope and exclusion tests (zero live store I/O)."""

    def __init__(
        self,
        *,
        programs: dict[str, dict] | None = None,
        aliases: dict[str, str] | None = None,
        sessions: dict[str, dict] | None = None,
    ) -> None:
        self.programs = programs or {}
        self.aliases = aliases or {}
        self.sessions = sessions or {}
        self.store = self

    def close(self) -> None:
        return None

    def resolve_boom_program(self, target: str) -> dict:
        if target in self.programs:
            return {"ok": True, "data": {"program": target}}
        if target in self.aliases:
            return {"ok": True, "data": {"program": self.aliases[target]}}
        return {"ok": False, "error": {"code": "not_found", "message": f"unresolved: {target}"}}

    def program(self, handle: str, *, live: bool = True) -> dict:
        del live
        row = self.programs.get(handle)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": handle}}
        return {"ok": True, "data": dict(row)}

    def open_sessions(self, *, socket=None, **kwargs) -> dict:
        del kwargs
        items = [dict(s) for s in self.sessions.values() if socket is None or s.get("socket") == socket]
        return {"ok": True, "items": items}

    def session(self, sid: str, *, live: bool = True) -> dict:
        del live
        row = self.sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": sid}}
        return {"ok": True, "data": dict(row)}

    def allocator(self, program: str) -> dict:
        del program
        return {"ok": False, "error": {"code": "not_found", "message": "none"}}


def test_three_scope_facts_else_unknown_target_program() -> None:
    import oc_view_research as research

    room = _ScopeRoom(
        programs={
            "[ap:PROG01]": {"id": "[ap:PROG01]", "excluded_families": ["deepseek"]},
        },
        sessions={
            "ses_w1": {"id": "ses_w1", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]", "engine": "opencode"},
        },
    )
    # Fact 1: Room.resolve_boom_program names P.
    s1 = research.resolve_boom_scope("[ap:PROG01]", room=room)
    assert s1.program == "[ap:PROG01]"
    assert s1.programless is False
    assert s1.exclusions == ("deepseek",)
    assert s1.source == "program"

    # Fact 2: target is a recorded session socket whose program names P.
    s2 = research.resolve_boom_scope("[ap:SOCK01]", room=room)
    assert s2.program == "[ap:PROG01]"
    assert s2.source == "session_socket"

    # Fact 3: explicit --programless with unknown target.
    s3 = research.resolve_boom_scope(None, programless=True, exclusions=["deepseek", "qwen"], room=room)
    assert s3.program is None
    assert s3.programless is True
    assert s3.exclusions == ("deepseek", "qwen")
    assert s3.source == "programless"

    # Anything else refuses unknown_target_program (never coerced to programless).
    with pytest.raises(research.ScopeError) as exc:
        research.resolve_boom_scope("[ap:UNKN99]", room=room)
    assert exc.value.code == "unknown_target_program"


def test_live_exclusions_reread_each_stage() -> None:
    import oc_view_research as research

    room = _ScopeRoom(
        programs={
            "[ap:PROG02]": {"id": "[ap:PROG02]", "excluded_families": []},
        }
    )
    scope = research.resolve_boom_scope("[ap:PROG02]", room=room)
    run = {"program": scope.program, "programless": False, "exclusions": list(scope.exclusions)}
    assert research.read_stage_exclusions(run, room=room) == ()

    # Tightening excluded_families during a wait governs the next stage read immediately.
    room.programs["[ap:PROG02]"]["excluded_families"] = ["deepseek", "glm", "kimi"]
    assert research.read_stage_exclusions(run, room=room) == ("deepseek", "glm", "kimi")


def test_unrecorded_exclusions_refuses_naming_set_exclusions() -> None:
    import oc_view_research as research

    room = _ScopeRoom(
        programs={
            "[ap:PROG03]": {"id": "[ap:PROG03]", "excluded_families": None},
        }
    )
    with pytest.raises(research.ScopeError) as exc:
        research.resolve_boom_scope("[ap:PROG03]", room=room)
    assert exc.value.code == "exclusions_not_recorded"
    assert "oc.sh room program-meta set [ap:PROG03] --exclusions <families>" in str(exc.value)
    assert "room exclusions set" not in str(exc.value)


def test_choice_refusal_names_current_exclusion_declaration(monkeypatch) -> None:
    import oc_view_research as research

    room = _ScopeRoom(
        programs={"[ap:PROG03]": {"id": "[ap:PROG03]", "excluded_families": []}},
    )

    def refuse(*args, **kwargs):
        raise research.posture.SeatChoiceError("exclusions are not recorded", code="not_recorded")

    monkeypatch.setattr(research.posture, "choose_seat", refuse)
    with pytest.raises(research.ScopeError) as exc:
        research.choose_boom_seat("gatherer", program="[ap:PROG03]", room=room)
    assert exc.value.code == "exclusions_not_recorded"
    assert "oc.sh room program-meta set [ap:PROG03] --exclusions <families>" in str(exc.value)
    assert "room exclusions set" not in str(exc.value)


def test_neon_answerer_deliverable_succeeds_when_conversation_unavailable(monkeypatch, tmp_path: Path) -> None:
    import allocator_providers
    import oc_view_answer
    import oc_view_research as research

    room = _ScopeRoom(
        programs={"[ap:PROG04]": {"id": "[ap:PROG04]", "excluded_families": ["deepseek"]}},
        sessions={
            "agy-test-0001": {
                "id": "agy-test-0001",
                "engine": "antigravity",
                "model": "gemini-4-neon",
                "variant": "xhigh",
                "login": "dan@personal",
                "context_window": 1_048_576,
                "transcript_path": None,  # conversation copy unavailable!
                "stop_kind": "done",
            }
        },
    )

    monkeypatch.setattr(
        allocator_providers,
        "model_entry",
        lambda model_id, path=None: {"window": 1_048_576},
    )

    class _FakeWF:
        async def call(self, family, verb, params=None):
            if family == "node" and verb == "read":
                return "clause text"
            if family == "anchor" and verb == "point.capture":
                return '{"success": true, "ap_id": "[ap:ANS001]"}'
            return "{}"

    async def fake_run_stage_seat(run, role, *, prepare, start, check, wf, log, progress=None, room=None, start_only=False):
        del start, wf, log, progress, room, start_only
        a_dir = research.attempt_folder(run["scratch"], role, 1)
        row = {
            "rung": 0,
            "attempt": 1,
            "attemptKey": research.attempt_key(run["runId"], role, 1),
            "attemptDir": str(a_dir),
            "agent": "quick-neon-xhigh",
            "model": "antigravity/gemini-4-neon#xhigh",
            "variant": "xhigh",
            "session": "agy-test-0001",
            "socket": "[ap:ANS001]",
            "end": {"phase": "done", "category": "done"},
            "nudged": False,
            "reasons": [],
        }
        await prepare(row, None)
        Path(row["deliverable"]).write_text("Verified standalone Neon answer body.", encoding="utf-8")
        run.setdefault("seats", {})[role] = [row]
        val = await check(row)
        return row, val

    monkeypatch.setattr(research, "run_stage_seat", fake_run_stage_seat)

    run = {
        "runId": "run-neon-1",
        "program": "[ap:PROG04]",
        "target": "[ap:PROG04]",
        "title": "Neon Program",
        "scratch": str(tmp_path),
        "result": "[ap:RES001]",
        "exclusions": ["deepseek"],
    }
    res = asyncio.run(oc_view_answer.answer(run, "Question prompt", wf=_FakeWF(), room=room))
    assert res["status"] == "ready"
    assert "Verified standalone Neon answer body." in res["text"]
    assert res["timing"] == "not known"
    assert res["message_count"] == "not known"
    assert res["tool_count"] == "not known"
    assert res["answerer"]["timing"] == "not known"
    assert res["answerer"]["message_count"] == "not known"
    assert res["answerer"]["tool_count"] == "not known"
    assert res["answerer"]["tool_count"] != 0
