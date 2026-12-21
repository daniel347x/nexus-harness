"""Unit 8 Chain 1 Chunk C tests: WO-6 Claude seat cap for relay roles & WO-15 Room pagination."""
from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from engine.login import fillers as login_fillers
from engine.operations.schema import ensure as ensure_operations
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused
from engine.state.schema import ensure as ensure_state
from engine.store import Store
import oc_standing
import seat_roles


def _write_f1_config(tmp_path: Path, *, claude_max_seats: int = 2) -> Path:
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps({"claude_max_seats": claude_max_seats, "claude_quota_seven_day": 0.95}),
        encoding="utf-8",
    )
    return cfg


def _seed_claude_session(
    store: Store,
    sid: str,
    *,
    role: str,
    live_state: str = "running",
) -> None:
    """Seed one Claude row; live_state='stopped' is a row our own stop act ended (stop_act_generation = generation)."""
    now = time.time()
    # [ap:40QKKD] rev 5 §2.1 14a/14c: live_state replaces the retired close_requested_at flag, and a Claude/Neon row
    # our act stopped carries stop_act_generation = generation.
    stop_act_generation = 1 if live_state == "stopped" else None
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions("
            "id, engine, role, holds_seat, covered_seq, close_on_done, generation, started_at, live_state, stop_act_generation"
            ") VALUES (?, 'claude', ?, 0, 0, 0, 1, ?, ?, ?)",
            (sid, role, now, live_state, stop_act_generation),
        )


def test_wo6_relay_roles_registered_and_capped_in_fillers_and_room(tmp_path: Path) -> None:
    """WO-6: relay-leg and relay-auditor validate in seat_roles.toml, appear in counted roles, and hit Dan's Claude seat cap."""
    doc = seat_roles.load_seat_roles()
    assert isinstance(doc, dict)
    assert login_fillers._counted_claude_roles() == seat_roles.concurrency_capped_roles() == tuple(doc["roles"]["concurrency_capped"])
    assert "manager_fork" in seat_roles.all_seat_roles()
    assert "manager_fork" in login_fillers._counted_claude_roles()
    assert "manager_fork" not in seat_roles.launchable_roles()

    for role in ("relay-leg", "relay-auditor"):
        assert role in seat_roles.all_seat_roles()
        assert role in seat_roles.launchable_roles()
        assert role in seat_roles.concurrency_capped_roles()
        assert role in login_fillers._counted_claude_roles()

    store = Store.memory()
    ensure_state(store)
    # [ap:40QKKD] rev 5 §2.2: the seat-cap count reads Room.running_sessions, whose rows project purge_state from purges.
    purge_schema.ensure(store)
    cfg_path = _write_f1_config(tmp_path, claude_max_seats=2)

    # Seed two running counted Claude sessions (one relay-leg, one relay-auditor) plus one uncounted manager.
    _seed_claude_session(store, "cc-mgr-1", role="manager")
    _seed_claude_session(store, "cc-relay-leg-1", role="relay-leg")
    _seed_claude_session(store, "cc-relay-aud-1", role="relay-auditor")
    _seed_claude_session(store, "cc-relay-closed-1", role="relay-leg", live_state="stopped")

    # Room.open_counted(engine="claude") counts both running relay roles and excludes manager/stopped.
    room = Room.over(store)
    counted_ans = room.open_counted(engine="claude")
    assert counted_ans["ok"] is True
    assert [row["id"] for row in counted_ans["items"]] == ["cc-relay-aud-1", "cc-relay-leg-1"]

    # Launching new Claude sessions with role="relay-leg", "relay-auditor", or "worker" hits claude_seat_cap_reached.
    for new_role in ("relay-leg", "relay-auditor", "worker"):
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc_info:
                login_fillers._check_claude_gate(
                    tx,
                    mode="start",
                    role=new_role,
                    session=f"cc-new-{new_role}",
                    args={},
                    pre={},
                    config_path=cfg_path,
                )
            assert exc_info.value.code == "claude_seat_cap_reached"
            assert exc_info.value.details["cap"] == 2
            assert exc_info.value.details["sessions"] == ["cc-relay-aud-1", "cc-relay-leg-1"]

    # Closing one relay session drops below cap so a new relay-leg passes the seat-cap check (reaching D5 preflight gate).
    with store.write("state") as tx:
        # [ap:40QKKD] rev 5 §4.1: our stop act writes live_state='stopped' and stop_act_generation = generation.
        tx.execute(
            "UPDATE sessions SET live_state = 'stopped', stop_act_generation = generation WHERE id = 'cc-relay-aud-1'"
        )
    with store.write("state") as tx:
        with pytest.raises(StateRefused) as exc_info:
            login_fillers._check_claude_gate(
                tx,
                mode="start",
                role="relay-leg",
                session="cc-new-relay-leg-ok",
                args={},
                pre={},
                config_path=cfg_path,
            )
        assert exc_info.value.code == "login_not_admitted"
    store.close()


def test_f29_manager_fork_is_counted_by_room_and_f1_from_registry() -> None:
    with Store.memory() as store:
        ensure_state(store)
        _seed_claude_session(store, "cc-fork-open", role="manager_fork")
        _seed_claude_session(store, "cc-fork-closed", role="manager_fork", live_state="stopped")
        _seed_claude_session(store, "cc-manager", role="manager")
        _seed_claude_session(store, "cc-conductor-fork", role="conductor_fork")
        answer = Room(store).open_counted("claude")
        assert answer["ok"] is True
        assert [row["id"] for row in answer["items"]] == ["cc-fork-open"]
        assert login_fillers._counted_claude_roles() == seat_roles.concurrency_capped_roles()


def test_wo15_standing_list_all_program_waits_multipage() -> None:
    """WO-15 (standing hunk): oc_standing._list_all_program_waits pages >200 rows via has_more/next_cursor and fails loudly on missing cursor."""
    store = Store.memory()
    ensure_state(store)
    ensure_operations(store)
    now = time.time()
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions("
            "id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done, generation, started_at"
            ") VALUES ('cc-primary', 'claude', 'manager', 'role:primary', 421, 1, 0, 0, 1, ?)",
            (now,),
        )
        for idx in range(205):
            prog = f"[ap:S{idx:05d}]"
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, started_by, excluded_families, lifecycle) "
                "VALUES (?, 'full', ?, ?, 'cc-primary', '[]', 'open')",
                (prog, f"Standing Program {idx}", now - 500 + idx),
            )
    with store.write("operations") as tx:
        for idx in range(205):
            prog = f"[ap:S{idx:05d}]"
            tx.execute(
                "INSERT INTO program_waits(program, waited_on_at, waited_on_by) VALUES (?, ?, 'cc-primary')",
                (prog, now - 300 + idx),
            )

    room = Room.over(store)
    rows = oc_standing._list_all_program_waits(room)
    assert len(rows) == 205
    assert rows[0]["program"] == "[ap:S00000]"
    assert rows[-1]["program"] == "[ap:S00204]"

    class _BrokenRoom:
        def program_waits(self, **_kwargs):
            return {"ok": True, "items": [{"program": "[ap:S00000]"}], "has_more": True, "next_cursor": None}

    with pytest.raises(oc_standing.StandingError, match="has_more without next_cursor") as exc_info:
        oc_standing._list_all_program_waits(_BrokenRoom())  # type: ignore[arg-type]
    assert exc_info.value.code == "room_error"
    store.close()
