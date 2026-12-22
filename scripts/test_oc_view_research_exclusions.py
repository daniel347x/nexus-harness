"""Targeted contract tests for Boom scope gate, live per-stage exclusions, and standalone Neon deliverable."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import pytest
from engine.prog.boom import Boom
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


_STORES = []


@pytest.fixture(autouse=True)
def _close_private_stores():
    yield
    while _STORES:
        _STORES.pop().close()


class _ScopeRoom(Room):
    """Real private Room over core program and session fixtures."""

    def __init__(
        self,
        *,
        programs: dict[str, dict] | None = None,
        aliases: dict[str, str] | None = None,
        sessions: dict[str, dict] | None = None,
    ) -> None:
        store = Store.memory()
        _STORES.append(store)
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges by PK.
        purge_schema.ensure(store)
        Boom.ensure(store)
        with store.write("state") as tx:
            for handle, row in (programs or {}).items():
                tx.execute(
                    "INSERT INTO programs(id, kind, lifecycle, excluded_families) VALUES (?, 'full', 'open', ?)",
                    (handle, json.dumps(row["excluded_families"]) if row["excluded_families"] is not None else None),
                )
            for sid, row in (sessions or {}).items():
                # [ap:40QKKD] rev 5 §2.1/§2.2: Room.running_sessions(socket=...) queries live_state='running'.
                values = {
                    "id": sid, "engine": "opencode", "role": "worker", "program_kind": "freestanding",
                    "close_on_done": 1, "holds_seat": 0, "covered_seq": 0, "started_at": 100,
                    "live_state": "running", "stop_kind": "done", **row,
                }
                names = list(values)
                tx.execute(
                    f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                    tuple(values[name] for name in names),
                )
        for alias, handle in (aliases or {}).items():
            Boom(store).register_program(handle.lower(), handle, aliases=[alias])
        super().__init__(store)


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
    assert s1.source == "core"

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
    run = {
        "program": "8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44",
        "programHandle": scope.program,
        "programless": False,
        "exclusions": list(scope.exclusions),
    }
    assert research.read_stage_exclusions(run, room=room) == ()

    # Tightening excluded_families during a wait governs the next stage read immediately.
    with room.store.write("state") as tx:
        tx.execute("UPDATE programs SET excluded_families=? WHERE id=?",
                   (json.dumps(["deepseek", "glm", "kimi"]), "[ap:PROG02]"))
    assert research.read_stage_exclusions(run, room=room) == ("deepseek", "glm", "kimi")


def test_read_stage_exclusions_uses_canonical_program_handle_for_migrated_uuid_run() -> None:
    """Migrated Boom runs put legacy program_uuid in run['program'] and canonical [ap:CORE] in run['programHandle']."""
    import oc_view_research as research
    import oc_view_run

    legacy_uuid = "8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44"
    room = _ScopeRoom(
        programs={
            "[ap:SWSMP1]": {"id": "[ap:SWSMP1]", "excluded_families": ["rule:no_chinese"]},
        },
    )
    boom = Boom(room.store)
    boom.register_program(legacy_uuid, "[ap:SWSMP1]", aliases=["sample-swarm"])
    enqueued = boom.enqueue_run(
        program_uuid=legacy_uuid,
        program="[ap:SWSMP1]",
        account_key="acct-sample-swarm-q1",
        is_standing=False,
        mode="tools",
        kind="full",
        config_model="anthropic/claude-opus-5-5",
        config_effort="xhigh",
        config_policy="default",
        hint="What changed?",
        detail={
            "programHandle": "[ap:SWSMP1]",
            "programless": False,
            "exclusions": ["rule:no_chinese"],
        },
        now=1000.0,
    )
    row = room.boom_run(enqueued["run"]["run_id"])["data"]
    run = oc_view_run._run_view(row)
    assert run["program"] == legacy_uuid
    assert run["programHandle"] == "[ap:SWSMP1]"
    assert research.read_stage_exclusions(run, room=room) == ("rule:no_chinese",)


def test_read_stage_exclusions_and_run_stage_seat_refuse_missing_program_handle_without_fallback(
    tmp_path: Path,
) -> None:
    """Non-programless runs require canonical programHandle; never fall back to run['program']."""
    import oc_view_research as research

    room = _ScopeRoom(
        programs={
            "[ap:SWSMP1]": {"id": "[ap:SWSMP1]", "excluded_families": ["rule:no_chinese"]},
        },
    )
    for raw_program in ("8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44", "[ap:SWSMP1]"):
        run = {"program": raw_program, "programless": False, "scratch": str(tmp_path)}
        with pytest.raises(research.ScopeError) as exc:
            research.read_stage_exclusions(run, room=room)
        assert exc.value.code == "unknown_target_program"

        with pytest.raises(research.ScopeError) as stage_exc:
            asyncio.run(
                research.run_stage_seat(
                    run,
                    "answerer",
                    prepare=None,
                    start=None,
                    check=None,
                    wf=None,
                    log=str(tmp_path / "stage.log"),
                    room=room,
                )
            )
        assert stage_exc.value.code == "unknown_target_program"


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
        research.choose_boom_seat("answerer", program="[ap:PROG03]", room=room)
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
                "effort": "xhigh",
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

    run = {
        "runId": "run-neon-1",
        "program": "[ap:PROG04]",
        "target": "[ap:PROG04]",
        "title": "Neon Program",
        "scratch": str(tmp_path),
        "result": "[ap:RES001]",
        "exclusions": ["deepseek"],
    }
    folder = research.attempt_folder(run["scratch"], "answerer", 1)
    path = folder / "answer.md"
    path.write_text("Verified standalone Neon answer body.", encoding="utf-8")
    run["seats"] = {"answerer": [{
        "rung": None, "attempt": 1, "attemptKey": research.attempt_key(run["runId"], "answerer", 1),
        "attemptDir": str(folder), "agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon",
        "variant": "xhigh", "session": "agy-test-0001", "socket": "[ap:ANS001]",
        "end": research._seat_terminal_end(room.session("agy-test-0001", live=False)["data"]),
        "deliverable": str(path), "unchecked": str(folder / "unchecked.md"), "reasons": [],
    }]}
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
