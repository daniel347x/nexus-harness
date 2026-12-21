"""Unit 2 checkpoint 2d tests for RB-3 single-source routing in `oc_backend.py`.

Private temporary files and in-memory stores only; zero live-store touches.
"""
from __future__ import annotations

import argparse
import inspect
import json
from pathlib import Path

import pytest

import oc_backend
import oc_client
import oc_seat
from engine.alloc import schema as alloc_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
from engine.state import programs, schema, sessions
from engine.store import Store
from engine.supervision import schema as supervision_schema


def test_no_environment_override(tmp_path, monkeypatch):
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(json.dumps({"claude_backend": "claude-code"}), encoding="utf-8")
    monkeypatch.setattr(oc_backend, "CONFIG_PATH", cfg)
    monkeypatch.setenv("OC_CLAUDE_BACKEND", "opencode")
    monkeypatch.setenv("OC_CLAUDE_MAX_SEATS", "1")
    monkeypatch.setenv("OC_CLAUDE_QUOTA_SEVEN_DAY", "0.1")

    settings = oc_backend.load_settings()
    assert settings == {"claude_backend": "claude", "claude_backend_source": ".oc_config.json claude_backend"}
    assert "claude_max_seats" not in settings
    assert "claude_quota_seven_day" not in settings
    assert oc_backend.backend_for("anthropic/claude-opus-5-5") == "claude"

    # Config file switch (not env) still routes anthropic to opencode loudly.
    cfg.write_text(json.dumps({"claude_backend": "opencode"}), encoding="utf-8")
    assert oc_backend.backend_for("anthropic/claude-opus-5-5", announce=False) == "opencode"


def test_one_call_per_start(monkeypatch):
    store = Store.memory()
    schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    refusals_schema.ensure(store)
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at)
                   VALUES ('ses_caller_one', 'opencode', 'conductor', 'freestanding', 0, 0, 0, 100.0)"""
            )
            programs.birth(
                tx,
                id="[ap:PRG101]",
                kind="full",
                title="Test",
                started_by="ses_caller_one",
                excluded_families=[],
                env={"OPENCODE_SESSION_ID": "ses_caller_one"},
                now=100.0,
            )

        calls: list[object] = []
        orig_backend_for = oc_backend.backend_for

        def counting_backend_for(target, **kwargs):
            calls.append(target)
            return orig_backend_for(target, **kwargs)

        monkeypatch.setattr(oc_backend, "backend_for", counting_backend_for)
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_worker_one"})
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))

        args = argparse.Namespace(
            agent="sol61-high",
            socket="[ap:SCK101]",
            program="[ap:PRG101]",
            lead=False,
            model="openai/gpt-6-sol",
            ladder=None,
            variant="high",
            target=None,
            title="w1",
            no_wait=True,
            no_auto_resume=False,
            queue=False,
            row=None,
            allow_gpt62=False,
            key="dispatch:[ap:PRG101]:[ap:SCK101]",
        )
        rc = oc_seat.cmd_dispatch(
            args,
            store=store,
            room=room,
            catalog={"models": {"openai/gpt-6-sol": {"family": "openai"}}, "rules": {}},
            env={"OPENCODE_SESSION_ID": "ses_caller_one"},
        )
        assert rc == 0
        assert len(calls) == 1
    finally:
        store.close()


def test_no_settings_parameter():
    sig_bf = inspect.signature(oc_backend.backend_for)
    assert "settings" not in sig_bf.parameters

    sig_ls = inspect.signature(oc_backend.load_settings)
    assert "environ" not in sig_ls.parameters
