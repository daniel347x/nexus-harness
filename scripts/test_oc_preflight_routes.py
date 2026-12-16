"""Unit 2 checkpoint 2d tests for `oc_preflight.py` routing, Antigravity variant refusal, and brief failure reporting."""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json

import pytest

import oc_backend
import oc_preflight
from engine.room import Room
from engine.state import programs as state_programs, schema as state_schema
from engine.store import Store


def test_route_error_named_not_opencode(monkeypatch, capsys):
    # claude_route MUST report ('error', why) when backend_for raises SeatError — NEVER 'opencode'.
    def boom(_target):
        raise oc_backend.SeatError("❌ model catalog unreadable", oc_backend.EXIT_ERROR)

    monkeypatch.setattr(oc_backend, "backend_for", boom)
    route, why = oc_preflight.claude_route("opus55")
    assert route == "error"
    assert "model catalog unreadable" in why

    # thinking_level_check MUST mark a failed line (never route to opencode).
    monkeypatch.setattr(oc_backend, "native_quick_worker", lambda _a: None)
    monkeypatch.setattr(oc_preflight, "agent_file_variant", lambda _a: (True, "high"))
    r = oc_preflight.Report()
    oc_preflight.thinking_level_check(r, "cast worker · opus55", "opus55", "high", seat=False)
    assert r.fail == 1
    assert r.opencode == []
    assert "❌" in capsys.readouterr().out

    # conductor_route MUST mark a failed line (never route to opencode).
    r2 = oc_preflight.Report()
    oc_preflight.conductor_route(r2, "anthropic/claude-opus-5-5", "high")
    assert r2.fail == 1
    assert r2.opencode == []


def test_agy_variant_refused_not_defaulted(capsys):
    # conductor_route MUST NOT inspect string prefixes (uses backend_for) and MUST refuse omitted/unsupported variant.
    src = inspect.getsource(oc_preflight.conductor_route)
    assert 'startswith("antigravity/")' not in src
    assert "backend_for" in src

    r_missing = oc_preflight.Report()
    oc_preflight.conductor_route(r_missing, "antigravity/gemini-4-neon", None)
    assert r_missing.fail == 1
    out = capsys.readouterr().out
    assert "❌" in out
    assert "missing thinking level" in out

    r_bad = oc_preflight.Report()
    oc_preflight.conductor_route(r_bad, "antigravity/gemini-4-neon", "nonexistent-level")
    assert r_bad.fail == 1
    out2 = capsys.readouterr().out
    assert "❌" in out2
    assert "not supported" in out2

    # Valid explicit variant succeeds cleanly
    r_ok = oc_preflight.Report()
    oc_preflight.conductor_route(r_ok, "antigravity/gemini-4-neon", "xhigh")
    assert r_ok.fail == 0
    assert r_ok.antigravity == ["Conductor --model antigravity/gemini-4-neon"]


def test_prior_session_gone_brief_failure_named(tmp_path, monkeypatch, capsys):
    # prior_session and legacy policy/quota helpers MUST be deleted.
    assert not hasattr(oc_preflight, "prior_session")
    src = inspect.getsource(oc_preflight)
    assert "program_interface" not in src
    assert "seats_tenures" not in src
    assert "Room.policy" not in src

    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, program_kind, role, seat, holds_seat, generation,
                covered_seq, close_on_done, started_at
            ) VALUES ('ses_birth_mgr', 'opencode', NULL, 'freestanding', 'manager', 'role:primary', 1, NULL, 0, 0, 900.0)
            """
        )
        state_programs.birth(
            tx,
            id="[ap:PRG301]",
            kind="full",
            title="Preflight program",
            started_by="ses_birth_mgr",
            excluded_families=[],
            brief="[ap:BRF301]",
            env={},
        )
    room = Room.over(store)

    class _FakeWorkflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def call(self, family: str, verb: str, params: dict):
            if family == "system" and verb == "broker.status":
                return json.dumps({"success": True, "endpoints": []})
            if family == "anchor" and verb == "point.resolve":
                return json.dumps({"success": True, "candidates": [{"name": params.get("ap_id")}]})
            return json.dumps({"success": True})

        async def read_note(self, handle: str):
            raise RuntimeError(f"simulated brief read failure on {handle}")

    monkeypatch.setattr(oc_preflight, "Workflowy", _FakeWorkflowy)
    monkeypatch.setattr(
        oc_preflight,
        "oc_request",
        lambda method, path, timeout=20: (
            (200, {"version": "1.0", "pid": 123})
            if path == "/api/info"
            else (200, [{"name": "workflowy", "status": {"status": "connected"}}])
        ),
    )

    try:
        args = argparse.Namespace(
            program="[ap:PRG301]",
            tabs=None,
            estates=None,
            no_estates=True,
            worker_clauses=None,
            no_worker_clauses=True,
            conductor_clauses=None,
            no_conductor_clauses=True,
            no_seats=True,
            attachments=None,
            no_attachments=True,
            brief=None,
            authority=None,
            model=None,
            variant=None,
            no_workflowy=False,
            no_probe_modes=True,
        )
        rc = asyncio.run(oc_preflight.run(args, room=room))
        out = capsys.readouterr().out
        # Brief read failure MUST be a named ❌ line and return exit 1 (never pass).
        assert rc == 1
        assert "❌ brief [ap:BRF301] readable" in out
        assert "simulated brief read failure" in out
        assert "✅ program lifecycle — open" in out
        assert "✅ program excluded_families — []" in out
    finally:
        store.close()
