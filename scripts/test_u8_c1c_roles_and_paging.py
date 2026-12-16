"""Unit 8 Chain 1 Chunk C tests: WO-6 Claude seat cap for relay roles & WO-15 Room pagination."""
from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from engine.login import fillers as login_fillers
from engine.room import Room
from engine.state import StateRefused
from engine.state.schema import ensure as ensure_state
from engine.store import Store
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
    close_requested_at: float | None = None,
) -> None:
    now = time.time()
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions("
            "id, engine, role, holds_seat, covered_seq, close_on_done, generation, started_at, close_requested_at"
            ") VALUES (?, 'claude', ?, 0, 0, 0, 1, ?, ?)",
            (sid, role, now, close_requested_at),
        )


def test_wo6_relay_roles_registered_and_capped_in_fillers_and_room(tmp_path: Path) -> None:
    """WO-6: relay-leg and relay-auditor validate in seat_roles.toml, appear in counted roles, and hit Dan's Claude seat cap."""
    doc = seat_roles.load_seat_roles()
    assert isinstance(doc, dict)

    for role in ("relay-leg", "relay-auditor"):
        assert role in seat_roles.all_seat_roles()
        assert role in seat_roles.launchable_roles()
        assert role in seat_roles.concurrency_capped_roles()
        assert role in login_fillers._counted_claude_roles()

    store = Store.memory()
    ensure_state(store)
    cfg_path = _write_f1_config(tmp_path, claude_max_seats=2)

    # Seed two open counted Claude sessions (one relay-leg, one relay-auditor) plus one uncounted manager.
    _seed_claude_session(store, "cc-mgr-1", role="manager")
    _seed_claude_session(store, "cc-relay-leg-1", role="relay-leg")
    _seed_claude_session(store, "cc-relay-aud-1", role="relay-auditor")
    _seed_claude_session(store, "cc-relay-closed-1", role="relay-leg", close_requested_at=time.time())

    # Room.open_counted(engine="claude") counts both open relay roles and excludes manager/closed.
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
        tx.execute("UPDATE sessions SET close_requested_at = ? WHERE id = 'cc-relay-aud-1'", (time.time(),))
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
