"""Unit 2 checkpoint 2d tests proving every existing-session command reads Room.session(S)['engine']."""
from __future__ import annotations

import argparse
import hashlib

import pytest

import oc_backend
import oc_client
import oc_seat
from engine.room import Room
from engine.state import programs, schema
from engine.store import Store


def _seed_store():
    store = Store.memory()
    schema.ensure(store)
    from engine.login import schema as login_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    binding = hashlib.sha256(b"secret-1").hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, generation, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, program_kind, close_on_done, covered_seq, started_at
            ) VALUES (
                'opaque_primary_mgr', 'claude', 'manager', 'anthropic/claude-opus-5-5', 1, 'boot-1', ?, '/tmp/r',
                'role:primary', 1, 1, 'freestanding', 0, 0, 100.0
            )""",
            (binding,),
        )
        programs.birth(
            tx,
            id="[ap:PRG201]",
            kind="full",
            title="Engine read test",
            started_by="opaque_primary_mgr",
            excluded_families=[],
            env={
                "CC_CONTEXT_EXECUTION_ID": "opaque_primary_mgr",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": "secret-1",
            },
            now=100.0,
        )
        # Deliberately non-prefixed / mismatched-syntax session IDs prove engine is NEVER inferred from ID syntax.
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, role, model, generation, boot_id, binding_sha256, run_dir,
                program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES (
                'ses_actually_claude_row', 'claude', '[ap:PRG201]', 'base', 'anthropic/claude-opus-5-5',
                1, 'boot-1', ?, '/tmp/r2', 'program', 0, 0, 0, 101.0
            )""",
            (binding,),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, role, requested_model,
                program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES (
                'cc-actually-opencode-row', 'opencode', '[ap:PRG201]', 'worker', 'openai/gpt-6-sol',
                'program', 0, 0, 0, 102.0
            )"""
        )
    return store, Room.over(store)


class _FakeHost:
    def __init__(self, store: Store | None = None):
        self.store = store
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, **params):
        self.calls.append((method, params))
        if method in ("fork", "launch") or (method == "antigravity" and params.get("operation") in ("fork", "launch")):
            sid = "new_claude_fork_id"
            eng = "antigravity" if method == "antigravity" else "claude"
            if self.store is not None:
                with self.store.write("state") as tx:
                    tx.execute(
                        """INSERT INTO sessions (
                            id, engine, program, socket, parent, role, model, requested_model,
                            generation, boot_id, run_dir, cwd, effort, program_kind, close_on_done, holds_seat, covered_seq, started_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'boot-1', '/tmp/r', ?, ?, ?, 0, 0, 0, 105.0)""",
                        (
                            sid,
                            eng,
                            params.get("program"),
                            params.get("socket_handle"),
                            params.get("parent"),
                            params.get("role", "worker"),
                            params.get("model"),
                            params.get("model"),
                            params.get("cwd") or "/tmp/cwd",
                            params.get("effort") or "high",
                            "program" if params.get("program") else "freestanding",
                        ),
                    )
            return {"session": sid}
        if method == "resume" or (method == "antigravity" and params.get("operation") == "resume"):
            return {"generation": 2}
        if method == "last_output":
            return {"text": "final claude reply"}
        return {"ok": True}


def test_fork_routes_on_the_rows_engine(monkeypatch):
    store, room = _seed_store()
    try:
        host = _FakeHost(store)
        # Even though base id starts with 'ses_', Room.session['engine'] == 'claude', so host fork_base runs.
        monkeypatch.setattr(
            oc_backend,
            "backend_for",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("backend_for must not be called on fork")),
        )
        args = argparse.Namespace(
            fork_self=False,
            base="ses_actually_claude_row",
            socket="[ap:SCK201]",
            parent_seat=None,
            model=None,
            variant="high",
            title=None,
            target=None,
            row=None,
            no_wait=True,
            no_auto_resume=False,
            queue=False,
            key="fork:ses_actually_claude_row:[ap:SCK201]",
        )
        env = {
            "CC_CONTEXT_EXECUTION_ID": "opaque_primary_mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "secret-1",
        }
        rc = oc_seat.cmd_fork(
            args,
            store=store,
            room=room,
            host=host,
            catalog={"models": {"anthropic/claude-opus-5-5": {"family": "claude"}}, "rules": {}},
            env=env,
        )
        assert rc == 0
        assert host.calls[0][0] == "fork"
        assert host.calls[0][1]["source_execution_id"] == "ses_actually_claude_row"
        assert host.calls[0][1]["model"] == "anthropic/claude-opus-5-5"
        assert host.calls[0][1]["effort"] == "high"
    finally:
        store.close()


def test_no_row_refuses_by_name():
    store, room = _seed_store()
    try:
        for fn, ns in (
            (oc_seat.cmd_state, argparse.Namespace(sid="missing_sid", json=False)),
            (oc_seat.cmd_info, argparse.Namespace(sid="missing_sid", tail=0, json=False)),
            (oc_seat.cmd_cancel, argparse.Namespace(sid="missing_sid", note="stop")),
        ):
            with pytest.raises(oc_backend.SeatError) as exc:
                fn(ns, store=store, room=room)
            assert exc.value.code == "no_session_row"

        # [ap:40QKKD] rev 5 §4.1 & fix 304541c1f ([ap:QUJ039], veto [ap:PYIXLH]): oc_seat.stop_session reads
        # Room.session(sid, tx=tx, live=False) inside Store.write after mark_stopped's I-3 check_caller, so an
        # unattested cmd_close refuses `no_identity` before any target lookup, and an attested I-3 caller refuses
        # a missing row with `no_session_row`.
        with pytest.raises(oc_backend.SeatError) as unauth_exc:
            oc_seat.cmd_close(argparse.Namespace(sid="missing_sid"), store=store, room=room, env={})
        assert unauth_exc.value.code == "no_identity"

        caller_env = {
            "CC_CONTEXT_EXECUTION_ID": "opaque_primary_mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "secret-1",
        }
        with pytest.raises(oc_backend.SeatError) as auth_exc:
            oc_seat.cmd_close(argparse.Namespace(sid="missing_sid"), store=store, room=room, env=caller_env)
        assert auth_exc.value.code == "no_session_row"
    finally:
        store.close()


def test_info_resume_cancel_read_the_rows_engine(monkeypatch, capsys):
    store, room = _seed_store()
    try:
        host = _FakeHost(store)
        oc_interrupts: list[str] = []
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: oc_interrupts.append(sid))

        # info on 'ses_actually_claude_row' reads the Claude conversation (engine='claude'), never OpenCode!
        import oc_claude_view
        monkeypatch.setattr(
            oc_claude_view,
            "conversation",
            lambda sid, room=None, **_: {"messages": [{"type": "assistant", "content": [{"type": "text", "text": "final claude reply"}]}]},
        )
        assert oc_seat.cmd_info(
            argparse.Namespace(sid="ses_actually_claude_row", tail=10, json=False),
            store=store,
            room=room,
            host=host,
            live=False,
        ) == 0
        out = capsys.readouterr().out
        assert "engine: claude" in out
        assert "tail_display: aude reply" in out
        assert not any(c[0] == "last_output" for c in host.calls)

        # resume on 'ses_actually_claude_row' uses host resume_session (engine='claude')
        env = {
            "CC_CONTEXT_EXECUTION_ID": "opaque_primary_mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "secret-1",
        }
        assert oc_seat.cmd_resume(
            argparse.Namespace(sid="ses_actually_claude_row", model=None, variant="high", follow_up=False),
            store=store,
            room=room,
            host=host,
            catalog={"models": {"anthropic/claude-opus-5-5": {"family": "claude"}}, "rules": {}},
            env=env,
        ) == 0
        assert host.calls[-1][0] == "resume"
        assert host.calls[-1][1]["execution_id"] == "ses_actually_claude_row"
        assert host.calls[-1][1]["effort"] == "high"

        # cancel on 'cc-actually-opencode-row' uses oc_client.oc_interrupt (engine='opencode'), never host!
        assert oc_seat.cmd_cancel(
            argparse.Namespace(sid="cc-actually-opencode-row", note="abort"),
            store=store,
            room=room,
            host=host,
        ) == 0
        assert oc_interrupts == ["cc-actually-opencode-row"]
    finally:
        store.close()
