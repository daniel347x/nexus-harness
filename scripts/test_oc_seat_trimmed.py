"""Purged-session refusal on resume and fork, and running-only socket listing, on real owners.

Tests only the lifecycle behaviours not covered by other L1 owned tests (Conductor M-26708):
- `oc_seat.resume_session` refuses a purged session (`purges.state='purged'`) with `session_deleted`
  before calling any host or OpenCode endpoint.
- `oc_seat.cmd_fork` (`--base` and `--self`), `Host.fork`, and `Runtime.fork` refuse a purged session
  with `session_deleted` before snapshot or launch work.
- `oc_seat.cmd_socket` lists only `Room.running_sessions` for the socket, omitting stopped and purged rows.

Private tmp_path SQLite stores only; zero live-store, live-host, or network touches.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_seat  # noqa: E402
from claude_headless import host as host_mod  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema  # noqa: E402
from engine.operations import schema as operations_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402


def _open_store(db_path: Path) -> Store:
    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    mark_schema.ensure(store)
    app_schema.ensure(store)
    desk_schema.ensure(store)
    neon_gate_schema.ensure(store)
    refusals_schema.ensure(store)
    return store


def _seed_session(
    store: Store,
    *,
    sid: str,
    engine: str,
    role: str = "worker",
    program: str | None = None,
    socket: str | None = "[ap:BASE01]",
    seat: str | None = None,
    holds_seat: int = 0,
    live_state: str = "stopped",
    generation: int | None = None,
    binding_secret: str | None = None,
    purged: bool = False,
) -> dict[str, str]:
    gen = generation if generation is not None else (None if engine == "opencode" else 1)
    binding_sha = (
        hashlib.sha256(binding_secret.encode("utf-8")).hexdigest()
        if binding_secret is not None
        else None
    )
    stop_act_gen = gen if (live_state == "stopped" and engine != "opencode") else None
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, program_kind, socket, role, seat, holds_seat,
                generation, binding_sha256, covered_seq, close_on_done, started_at,
                live_state, last_activity_at, stop_act_generation, model, effort
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1000.0, ?, 1000.0, ?, ?, 'high')
            """,
            (
                sid,
                engine,
                program,
                "program" if program else "freestanding",
                socket,
                role,
                seat,
                holds_seat,
                gen,
                binding_sha,
                live_state,
                stop_act_gen,
                "anthropic/claude-opus-5-5" if engine == "claude" else (
                    "antigravity/gemini-4-neon" if engine == "antigravity" else None
                ),
            ),
        )
    if purged:
        with store.write("purge") as tx:
            tx.execute(
                """
                INSERT INTO purges (target, engine, state, members_json, ended_at, why)
                VALUES (?, ?, 'purged', '[]', '2026-12-20T00:00:00Z', 'test_purged')
                """,
                (sid, engine),
            )
    if engine == "claude":
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(gen or 1),
            "CC_CONTEXT_BINDING": binding_secret or "",
        }
    if engine == "antigravity":
        return {
            "AGY_CONTEXT_EXECUTION_ID": sid,
            "AGY_CONTEXT_GENERATION": str(gen or 1),
            "AGY_CONTEXT_BINDING": binding_secret or "",
        }
    return {"OPENCODE_SESSION_ID": sid}


class _FailHost:
    def call(self, method: str, **params: Any) -> Any:
        pytest.fail(f"host.call({method!r}) must not run on a purged session")


@pytest.mark.parametrize(
    "engine,sid",
    [
        ("claude", "cc-purged-res"),
        ("antigravity", "agy-purged-res"),
        ("opencode", "ses_purged_res"),
    ],
)
def test_resume_session_refuses_purged_session_with_session_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str, sid: str
) -> None:
    store = _open_store(tmp_path / f"res_{engine}.sqlite3")
    room = Room.over(store)
    try:
        mgr_env = _seed_session(
            store,
            sid="cc-mgr-res",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
            live_state="running",
            binding_secret="mgr-secret",
        )
        _seed_session(store, sid=sid, engine=engine, live_state="stopped", purged=True)
        monkeypatch.setattr(
            oc_client, "oc_interrupt", lambda *_a, **_kw: pytest.fail("oc_interrupt must not run on purged")
        )
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.resume_session(sid, store=store, room=room, host=_FailHost(), env=mgr_env)
        assert exc.value.code == "session_deleted"
    finally:
        store.close()


@pytest.mark.parametrize(
    "engine,sid",
    [
        ("claude", "cc-purged-fork"),
        ("antigravity", "agy-purged-fork"),
        ("opencode", "ses_purged_fork"),
    ],
)
def test_cmd_fork_base_refuses_purged_session_with_session_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str, sid: str
) -> None:
    store = _open_store(tmp_path / f"fork_{engine}.sqlite3")
    room = Room.over(store)
    try:
        _seed_session(store, sid=sid, engine=engine, socket="[ap:BASE01]", live_state="stopped", purged=True)
        monkeypatch.setattr(
            oc_seat,
            "dispatch_two_tx",
            lambda *_a, **_kw: pytest.fail("dispatch_two_tx must not run on a purged base"),
        )
        args = argparse.Namespace(
            fork_self=False,
            base=sid,
            socket="[ap:FORK02]",
            parent_seat=None,
            model=None,
            variant=None,
            title=None,
            row=None,
            target=None,
            queue=False,
            keep_open=False,
            no_auto_resume=False,
            no_wait=True,
            cwd=None,
            key=None,
        )
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.cmd_fork(args, store=store, room=room, host=_FailHost())
        assert exc.value.code == "session_deleted"
    finally:
        store.close()


def test_cmd_fork_self_refuses_purged_caller_with_session_deleted(tmp_path: Path) -> None:
    store = _open_store(tmp_path / "fork_self.sqlite3")
    room = Room.over(store)
    try:
        cond_env = _seed_session(
            store,
            sid="cc-purged-cond",
            engine="claude",
            role="conductor",
            live_state="stopped",
            binding_secret="cond-secret",
            purged=True,
        )
        args = argparse.Namespace(
            fork_self=True,
            returns=(),
            note="check",
            before=None,
            override_context=False,
            variant=None,
            cwd=None,
            row=None,
            no_wait=True,
            no_auto_resume=False,
        )
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.cmd_fork(args, store=store, room=room, host=_FailHost(), env=cond_env)
        assert exc.value.code == "session_deleted"
    finally:
        store.close()


@pytest.mark.parametrize("engine,sid", [("claude", "cc-host-purged"), ("antigravity", "agy-host-purged")])
def test_host_and_neon_fork_refuse_purged_base_with_session_deleted(
    tmp_path: Path, engine: str, sid: str
) -> None:
    store = _open_store(tmp_path / f"host_fork_{engine}.sqlite3")
    try:
        _seed_session(store, sid=sid, engine=engine, live_state="stopped", purged=True)
        h = host_mod.Host(
            root=tmp_path / f"host_{engine}",
            socket_path=tmp_path / f"host_{engine}.sock",
            engine_store=store,
        )
        with pytest.raises(host_mod.SendBusy) as exc:
            if engine == "claude":
                asyncio.run(h.fork(source_execution_id=sid))
            else:
                asyncio.run(h.antigravity.fork(source_execution_id=sid))
        assert exc.value.code == "session_deleted"
    finally:
        store.close()


def test_cmd_socket_lists_only_running_sessions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _open_store(tmp_path / "socket_running.sqlite3")
    room = Room.over(store)
    try:
        _seed_session(store, sid="cc-run-1", engine="claude", socket="[ap:SOCK10]", live_state="running")
        _seed_session(store, sid="cc-stop-2", engine="claude", socket="[ap:SOCK10]", live_state="stopped")
        _seed_session(
            store, sid="cc-purge-3", engine="claude", socket="[ap:SOCK10]", live_state="stopped", purged=True
        )
        _seed_session(store, sid="ses_other_4", engine="opencode", socket="[ap:OTHER9]", live_state="running")

        rc = oc_seat.cmd_socket(
            argparse.Namespace(socket="[ap:SOCK10]", json=True),
            store=store,
            room=room,
            live=False,
        )
        assert rc == 0
        items = json.loads(capsys.readouterr().out)
        assert [row["id"] for row in items] == ["cc-run-1"]

        rc_txt = oc_seat.cmd_socket(
            argparse.Namespace(socket="[ap:SOCK10]", json=False),
            store=store,
            room=room,
            live=False,
        )
        out_txt = capsys.readouterr().out
        assert rc_txt == 0
        assert "cc-run-1" in out_txt
        assert "cc-stop-2" not in out_txt
        assert "cc-purge-3" not in out_txt
    finally:
        store.close()
