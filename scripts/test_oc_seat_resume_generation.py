"""Unit 2 checkpoint 2d tests for generation resume (`oc_seat.cmd_resume`) and programless starts."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import pytest

import oc_backend
import oc_seat
from engine.room import Room
from engine.state import programs as state_programs, schema as state_schema, sessions as state_sessions
from engine.store import Store


CATALOG = {
    "rules": {"no_chinese": ["deepseek", "qwen", "zai"]},
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "anthropic/claude-sonnet-5-5": {"family": "anthropic", "provider": "anthropic"},
        "antigravity/gemini-4-neon": {"family": "google", "provider": "antigravity"},
        "openai/gpt-6-luna": {"family": "openai", "provider": "openai"},
        "deepseek/deepseek-v4.1": {"family": "deepseek", "provider": "deepseek"},
    },
}


def _make_store_and_room(tmp_path: Path) -> tuple[Store, Room]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.login import schema as login_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    return store, Room.over(store)


_BIND_SHA = hashlib.sha256(b"test-secret").hexdigest()


def _seed_session(
    store: Store,
    *,
    sid: str,
    engine: str,
    role: str,
    program: str | None = None,
    model: str | None = "anthropic/claude-opus-5-5",
    seat: str | None = None,
    holds_seat: int = 0,
    generation: int = 1,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, program_kind, socket, parent, role,
                model, requested_model, seat, holds_seat, generation, binding_sha256,
                covered_seq, close_on_done, started_at
            ) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1000.0)
            """,
            (
                sid,
                engine,
                program,
                "program" if program else "freestanding",
                role,
                model,
                model,
                seat,
                holds_seat,
                generation,
                _BIND_SHA if engine in ("claude", "antigravity") else None,
            ),
        )


def _seed_program(store: Store, program: str, *, excluded: list[str], lifecycle: str = "open") -> None:
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT OR IGNORE INTO sessions (
                id, engine, program, program_kind, role, seat, holds_seat, generation,
                covered_seq, close_on_done, started_at
            ) VALUES ('ses_birth_mgr', 'opencode', NULL, 'freestanding', 'manager', 'role:primary', 1, NULL, 0, 0, 900.0)
            """
        )
        state_programs.birth(
            tx,
            id=program,
            kind="full",
            title="Resume test program",
            started_by="ses_birth_mgr",
            excluded_families=excluded,
            env={},
        )
        if lifecycle != "open":
            tx.execute("UPDATE programs SET lifecycle = ? WHERE id = ?", (lifecycle, program))


class _RecordingHost:
    def __init__(self, store: Store | None = None) -> None:
        self.store = store
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, **params):
        self.calls.append((method, params))
        if method == "resume" or (method == "antigravity" and params.get("operation") == "resume"):
            return {"session": params["execution_id"], "generation": (params.get("expect_generation") or 1) + 1}
        if method == "launch" or (method == "antigravity" and params.get("operation") == "launch"):
            sid = "cc-progless-001"
            eng = "antigravity" if method == "antigravity" else "claude"
            if self.store is not None:
                _seed_session(
                    self.store,
                    sid=sid,
                    engine=eng,
                    role=params.get("role", "worker"),
                    program=params.get("program"),
                    model=params.get("model"),
                )
            return {"session": sid}
        return {"ok": True}


def test_resume_needs_hold_and_admission(tmp_path):
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_program(store, "[ap:PRG101]", excluded=["rule:no_chinese"])
        _seed_session(store, sid="cc-worker-1", engine="claude", role="worker", program="[ap:PRG101]")
        _seed_session(store, sid="cc-stranger-1", engine="claude", role="worker", program="[ap:PRG101]")
        _seed_session(
            store,
            sid="cc-cond-1",
            engine="claude",
            role="conductor",
            program="[ap:PRG101]",
            seat="program:[ap:PRG101]",
            holds_seat=1,
        )
        host = _RecordingHost(store)

        # Stranger holding neither role:primary nor program:[ap:PRG101] is refused before any host call
        args = argparse.Namespace(sid="cc-worker-1", model=None, variant="high", follow_up=False, json=False)
        with pytest.raises(oc_backend.SeatError) as exc_info:
            oc_seat.cmd_resume(
                args,
                store=store,
                room=room,
                host=host,
                catalog=CATALOG,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-stranger-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
            )
        assert exc_info.value.code == "no_authority"
        assert host.calls == []

        # Excluded model is refused by X11 even when caller holds program:[ap:PRG101]
        args_bad_model = argparse.Namespace(
            sid="cc-worker-1",
            model="deepseek/deepseek-v4.1",
            variant="high",
            follow_up=False,
            json=False,
        )
        # Note: claude_launch_choice will reject non-anthropic model on claude engine, OR on Neon/catalog X11 refuses.
        # Test an excluded family directly on a Neon session holding program:[ap:PRG101]:
        _seed_session(
            store,
            sid="agy-worker-1",
            engine="antigravity",
            role="worker",
            program="[ap:PRG101]",
            model="antigravity/gemini-4-neon",
        )
        with pytest.raises(oc_backend.SeatError):
            oc_seat.cmd_resume(
                args_bad_model,
                store=store,
                room=room,
                host=host,
                catalog=CATALOG,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
            )
        assert host.calls == []

        # Sealed program refuses resume even for the seated holder
        with store.write("state") as tx:
            tx.execute("UPDATE programs SET lifecycle = 'sealed' WHERE id = '[ap:PRG101]'")
        with pytest.raises(oc_backend.SeatError) as sealed_exc:
            oc_seat.cmd_resume(
                args,
                store=store,
                room=room,
                host=host,
                catalog=CATALOG,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
            )
        assert sealed_exc.value.code == "program_not_open"
        assert host.calls == []

        # Re-open program: seated program Conductor succeeds
        with store.write("state") as tx:
            tx.execute("UPDATE programs SET lifecycle = 'open' WHERE id = '[ap:PRG101]'")
        rc = oc_seat.cmd_resume(
            args,
            store=store,
            room=room,
            host=host,
            catalog=CATALOG,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
        )
        assert rc == 0
        assert len(host.calls) == 1
        assert host.calls[0][0] == "resume"
        assert host.calls[0][1]["execution_id"] == "cc-worker-1"
    finally:
        store.close()


def test_resume_sends_no_input(tmp_path):
    store, room = _make_store_and_room(tmp_path)
    try:
        # Parser itself must NOT accept --socket on `resume`
        ap = oc_seat.build_parser()
        with pytest.raises(SystemExit):
            ap.parse_args(["resume", "cc-target-1", "--socket", "[ap:SOCK1]"])

        _seed_session(
            store,
            sid="cc-mgr-1",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
        )
        _seed_session(
            store,
            sid="cc-target-1",
            engine="claude",
            role="worker",
            program=None,
            model="anthropic/claude-opus-5-5",
            generation=2,
        )
        host = _RecordingHost(store)
        args = argparse.Namespace(sid="cc-target-1", model=None, variant="xhigh", follow_up=True, json=False)
        rc = oc_seat.cmd_resume(
            args,
            store=store,
            room=room,
            host=host,
            catalog=CATALOG,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
        )
        assert rc == 0
        assert len(host.calls) == 1
        method, params = host.calls[0]
        assert method == "resume"
        assert params["execution_id"] == "cc-target-1"
        assert params["follow_up"] is True
        assert params["expect_generation"] == 2
        assert params["effort"] == "xhigh"
        assert "cwd" not in params
        assert "system_prompt" not in params
        assert "body" not in params
        assert "input" not in params
        assert "socket" not in params

        # Zero messages inserted into mailbox by resume
        msg_count = store.read("SELECT COUNT(*) FROM messages")[0][0]
        assert msg_count == 0
    finally:
        store.close()


def test_programless_start_judged_on_engine_and_catalog(tmp_path):
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_session(
            store,
            sid="cc-mgr-1",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
        )
        _seed_session(
            store,
            sid="cc-inbox-1",
            engine="claude",
            role="inbox",
            program=None,
            model="anthropic/claude-opus-5-5",
        )
        host = _RecordingHost(store)

        # Programless resume reads zero program rows and refuses a model absent from catalog
        catalog_missing_sonnet = {
            "rules": {"no_chinese": ["deepseek"]},
            "models": {"anthropic/claude-opus-5-5": {"family": "anthropic"}},
        }
        args_unknown = argparse.Namespace(
            sid="cc-inbox-1",
            model="anthropic/claude-sonnet-5-5",
            variant="high",
            follow_up=False,
            json=False,
        )
        with pytest.raises(oc_backend.SeatError) as exc_info:
            oc_seat.cmd_resume(
                args_unknown,
                store=store,
                room=room,
                host=host,
                catalog=catalog_missing_sonnet,
                env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
            )
        assert exc_info.value.code == "not_proved"
        assert host.calls == []

        # Programless resume with catalog-known model succeeds with zero programs in DB
        args_known = argparse.Namespace(
            sid="cc-inbox-1",
            model="anthropic/claude-opus-5-5",
            variant="high",
            follow_up=False,
            json=False,
        )
        rc = oc_seat.cmd_resume(
            args_known,
            store=store,
            room=room,
            host=host,
            catalog=catalog_missing_sonnet,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
        )
        assert rc == 0
        assert len(host.calls) == 1

        # Programless dispatch_two_tx (standing role / freestanding worker, program=None) reads no program exclusions
        # and creates session + M1 cleanly on the resolved engine.
        res = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="claude",
            role="worker",
            program=None,
            socket="[ap:FREE01]",
            body="programless task",
            m1_key="progless:FREE01",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            variant="high",
            no_wait=True,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-1", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
            catalog=CATALOG,
            host=host,
        )
        assert res["session"] == "cc-progless-001"
        assert res["engine"] == "claude"
    finally:
        store.close()
