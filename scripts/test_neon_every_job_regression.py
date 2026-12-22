"""Real-launch-path regressions proving formerly refused background/standing jobs launch on Neon
when the Neon start gate is open and still refuse ``neon_gate_closed`` when it is closed ([ap:06IPOJ]).

Every test exercises real owners over a private tmp_path store (zero live DB, zero live host,
zero spawned processes, zero HOME mutation):
- real Store + Room + F1/F3/F5/F6/F8 fillers + engine.neon_gate.require_open
- real oc_seat_posture.choose_seat + oc_seat.prepare_launch_inputs + oc_seat.dispatch_two_tx
  + oc_seat._start_engine_session
- real Host.dispatch + NeonRuntime.dispatch via host_contract.ContractHost
- real oc_engine._default_start_daily_seat and oc_standing.hand_over
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import host_contract  # noqa: E402
import oc_backend  # noqa: E402
import oc_engine  # noqa: E402
import oc_seat  # noqa: E402
import oc_standing  # noqa: E402
from engine import identity, state as state_pkg  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.alloc.store import Allocator  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema, set_gate  # noqa: E402
from engine.operations import schema as ops_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, schema as state_schema, sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as sup_schema  # noqa: E402


def _open_world(tmp_path: Path) -> tuple[Store, Room, Path, Path, dict[str, str]]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    login_schema.ensure(store)
    alloc_schema.ensure(store)
    neon_gate_schema.ensure(store)
    desk_schema.ensure(store)
    ops_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    app_schema.ensure(store)
    sup_schema.ensure(store)
    refusals_schema.ensure(store)

    cfg = tmp_path / "oc_config.json"
    cfg.write_text(json.dumps({"claude_max_seats": 50}), encoding="utf-8")
    run_dir = tmp_path / "runs"
    run_dir.mkdir(parents=True, exist_ok=True)

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, program_kind, close_on_done,
                seat, seat_number, holds_seat, covered_seq, started_at
            ) VALUES (
                'ses_primary', 'opencode', 'manager', 'openai/gpt-6.1-sol',
                'freestanding', 0, 'role:primary', 1, 1, 0, 100.0
            )"""
        )

    return store, Room(store), cfg, run_dir, {"OPENCODE_SESSION_ID": "ses_primary"}


def _make_contract_host(
    store: Store,
    *,
    config_path: Path,
    run_dir: Path,
    cwd: Path,
    prefix: str,
) -> host_contract.ContractHost:
    """ContractHost whose real Host.dispatch -> NeonRuntime.launch runs real sessions.start + F1/F3 X1."""
    seq = {"n": 0}

    def _on_neon_launch(params: dict[str, Any]) -> dict[str, Any]:
        seq["n"] += 1
        sid = f"agy-{prefix}-{seq['n']:04d}"
        core_row: dict[str, Any] = {
            "id": sid,
            "engine": "antigravity",
            "program": params.get("program"),
            "program_kind": params.get("program_kind") or ("program" if params.get("program") else "freestanding"),
            "socket": params.get("socket_handle"),
            "parent": params.get("parent"),
            "role": params.get("role") or "worker",
            "requested_model": params.get("model"),
            "requested_ladder": params.get("requested_ladder"),
            "requested_rung": params.get("requested_rung"),
            "seat": params.get("seat"),
            "generation": 1,
            "boot_id": "boot-reg",
            "binding_sha256": hashlib.sha256(sid.encode()).hexdigest(),
            "run_dir": str(run_dir),
            "cwd": str(params.get("cwd") or cwd),
            "effort": params.get("effort") or "xhigh",
            "close_on_done": params.get("close_on_done", 1),
            "prompt_source": params.get("prompt_source"),
        }
        if core_row["program"] is None and params.get("excluded_families") is not None:
            core_row["excluded_families"] = list(params["excluded_families"])
        try:
            with store.write(state_pkg.start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=core_row,
                    caller_check=params.get("caller_check"),
                    require_seat=params.get("require_seat"),
                    attested_job_start=params.get("attested_job_start", False),
                    env={} if params.get("attested_job_start") else None,
                    preflight={"config_path": str(config_path)},
                    start_args=params.get("start_args"),
                    catalog=oc_seat.load_provider_catalog(),
                    now=200.0 + seq["n"],
                )
        except StateRefused as exc:
            raise oc_backend.SeatError(
                f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code
            ) from None
        return {"session": sid, "execution_id": sid, "generation": 1}

    return host_contract.ContractHost(replies={"antigravity:launch": _on_neon_launch})


def test_daily_seat_launches_on_neon_when_gate_open_and_refuses_when_gate_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real oc_engine._default_start_daily_seat -> choose_seat -> dispatch_two_tx -> ContractHost -> F3 X1 neon_gate."""
    store, room, cfg, run_dir, primary_env = _open_world(tmp_path)
    folder = tmp_path / "daily" / "DP-neon"
    folder.mkdir(parents=True)
    try:
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-daily"))
        monkeypatch.setattr(
            oc_engine,
            "DAILY_SEAT",
            {
                "agent": "quick-neon-xhigh",
                "model": "antigravity/gemini-4-neon",
                "effort": "xhigh",
                "context_target": 0.6,
            },
        )
        chost = _make_contract_host(store, config_path=cfg, run_dir=run_dir, cwd=folder, prefix="daily")
        monkeypatch.setattr(oc_backend, "connect", lambda **_kw: chost)

        # 1. Closed Neon gate -> refused with neon_gate_closed, zero new session row, zero M1.
        set_gate(store, state="closed", expected_version=0, caller="ses_primary", env=primary_env, now=150.0)
        with pytest.raises(oc_backend.SeatError) as exc_closed:
            oc_engine._default_start_daily_seat(
                store=store,
                run_id="DP-neon-closed",
                folder=folder,
                brief_text="Daily Neon closed brief",
                env={},
                catalog=None,
            )
        assert exc_closed.value.code == "neon_gate_closed"
        assert room.session("agy-daily-0001", live=False)["ok"] is False
        assert room.message_by_key("engine-daily:DP-neon-closed")["ok"] is False

        # 2. Open Neon gate -> formerly refused daily job starts on Neon and commits M1.
        set_gate(store, state="open", expected_version=1, caller="ses_primary", env=primary_env, now=160.0)
        res = oc_engine._default_start_daily_seat(
            store=store,
            run_id="DP-neon-open",
            folder=folder,
            brief_text="Daily Neon open brief",
            env={},
            catalog=None,
        )
        sid = res["session"]
        assert sid == "agy-daily-0002"
        assert len(chost.reached) == 2 and all(m == "antigravity:launch" for m, _ in chost.reached)
        sess = room.session(sid, live=False)["data"]
        assert sess["engine"] == "antigravity"
        assert sess["row"] == "MGR_TOOL"
        assert sess["started_by_job"] == "job:oc-engine-daily"
        m1 = room.message_by_key("engine-daily:DP-neon-open")
        assert m1["ok"] is True and m1["data"]["to"] == sid
    finally:
        store.close()


def test_standing_inbox_hand_over_launches_on_neon_when_gate_open_and_refuses_when_gate_closed(
    tmp_path: Path,
) -> None:
    """Real oc_standing.hand_over('inbox') -> choose_seat -> _start_engine_session -> ContractHost -> F3 X1 neon_gate."""
    store, room, cfg, run_dir, primary_env = _open_world(tmp_path)
    cwd = tmp_path / "standing-cwd"
    cwd.mkdir()
    try:
        alloc = Allocator(store)
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:inbox_agent",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "inbox_agent",
                "roles_json": ["inbox agent", "inbox_agent"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "neon-xhigh"}],
            caller="ses_primary",
            env=primary_env,
        )
        chost = _make_contract_host(store, config_path=cfg, run_dir=run_dir, cwd=cwd, prefix="inbox")

        # 1. Closed Neon gate -> inbox hand-over refuses neon_gate_closed and leaves role:inbox unseated.
        set_gate(store, state="closed", expected_version=0, caller="ses_primary", env=primary_env, now=150.0)
        with pytest.raises(oc_standing.StandingError) as exc_closed:
            oc_standing.hand_over(
                "inbox",
                number=1,
                store=store,
                room=room,
                env=primary_env,
                now=155.0,
                host=chost,
            )
        assert exc_closed.value.code == "neon_gate_closed"
        assert room.seat("role:inbox")["data"]["status"] == "no_holder"
        assert room.session("agy-inbox-0001", live=False)["ok"] is False

        # 2. Open Neon gate -> formerly refused inbox standing role launches and seats on Neon.
        set_gate(store, state="open", expected_version=1, caller="ses_primary", env=primary_env, now=160.0)
        res = oc_standing.hand_over(
            "inbox",
            number=1,
            store=store,
            room=room,
            env=primary_env,
            now=165.0,
            host=chost,
        )
        assert res["mode"] == "start"
        assert res["engine"] == "antigravity"
        assert res["seat_number"] == 1
        sid = res["session"]
        assert sid == "agy-inbox-0002"
        seat = room.seat("role:inbox")["data"]
        assert seat["status"] == "held" and seat["holder"] == sid
        sess = room.session(sid, live=False)["data"]
        assert sess["engine"] == "antigravity"
        assert sess["row"] == "MGR_TOOL.inbox"
        assert sess["seat"] == "role:inbox"
        assert room.message_by_key("bind:role:inbox:1")["ok"] is True
    finally:
        store.close()
